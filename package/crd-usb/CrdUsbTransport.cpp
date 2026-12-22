// SPDX-License-Identifier: MIT
#include "CrdUsbTransport.h"
#include "usb_msc.h"
#include "CrdReadCache.h"

#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOLib.h>
#include <kern/task.h>
#include <pexpert/pexpert.h>

extern "C" void crd_bootlog_start(void);

namespace {
constexpr IOByteCount kXhciBytes = 0x8000;
constexpr IOByteCount kArenaBytes = 1024 * 1024;
constexpr uint32_t kSectorsPerBlock = 4096 / CRD_USB_SECTOR_BYTES;

crd_usb_msc storage;
IOBufferMemoryDescriptor *arena;
IOMemoryMap *registers;
IOLock *ioLock;
uint64_t firstSector;
uint64_t endSector;
bool storageReady;
bool busy;
CrdReadCache readCache;
static_assert(CRD_USB_READ_BYTES == 16 * 4096, "cache transport chunk");
uint64_t readCount, readBytes, readTime, readWait, readErrors;

bool claimBus()
{
    return !__atomic_exchange_n(&busy, true, __ATOMIC_ACQUIRE);
}

void releaseBus()
{
    __atomic_store_n(&busy, false, __ATOMIC_RELEASE);
}
}

extern "C" uint32_t xhci_rd32(uintptr_t address)
{
    return *reinterpret_cast<volatile uint32_t *>(address);
}

extern "C" void xhci_wr32(uintptr_t address, uint32_t value)
{
    *reinterpret_cast<volatile uint32_t *>(address) = value;
}

extern "C" uint64_t xhci_rd64(uintptr_t address)
{
    return *reinterpret_cast<volatile uint64_t *>(address);
}

extern "C" void xhci_wr64(uintptr_t address, uint64_t value)
{
    *reinterpret_cast<volatile uint64_t *>(address) = value;
}

extern "C" void xhci_delay_us(uint64_t us)
{
    if (us >= 1000) {
        IOSleep(static_cast<unsigned>(us / 1000));
        us %= 1000;
    }
    if (us) IODelay(static_cast<unsigned>(us));
}

static uint32_t counterHz()
{
    uint64_t hz;
    asm volatile("mrs %0, cntfrq_el0" : "=r"(hz));
    return static_cast<uint32_t>(hz);
}

extern "C" uint64_t xhci_now_us(void)
{
    uint64_t ticks;
    asm volatile("mrs %0, cntvct_el0" : "=r"(ticks));
    return crd_ticks_us(ticks, counterHz());
}

bool crdUsbStart(const char **reason)
{
    if (storageReady) return true;
    uint64_t base = 0, port = 0, sectors = 0;
    if (!PE_parse_boot_argn("crd-usb-root-lba", &firstSector, sizeof(firstSector))) {
        printf("Crd diagnostic stop: reached XNU storage, USB root not bound. No xHCI access.\n");
        *reason = "CRD diagnostic stop: USB root not bound";
        return false;
    }
    if (!PE_parse_boot_argn("crd-xhci", &base, sizeof(base)) ||
        !PE_parse_boot_argn("crd-port", &port, sizeof(port)) || !crd_usb_sid(base, port)) {
        printf("Crd USB: no supported direct UEFI boot route, xHCI untouched\n");
        *reason = "Crd USB missing or unsupported firmware boot route";
        return false;
    }
    const uint32_t hz = counterHz();
    if (!hz) {
        *reason = "Crd USB CNTFRQ_EL0 unavailable";
        return false;
    }
    if (!PE_parse_boot_argn("crd-usb-root-sectors", &sectors, sizeof(sectors)) ||
        !crd_usb_extent(firstSector, sectors, UINT32_MAX)) {
        *reason = "Crd USB root extent missing or unaligned";
        return false;
    }
    endSector = firstSector + sectors;
    printf("Crd USB: UEFI xHCI=0x%llx port=%u CNTFRQ=%u SMMU SID=0x%x (IORT) translation=unknown\n",
           (unsigned long long)base, (unsigned)port, hz, crd_usb_sid(base, port));
    IODeviceMemory *mmio = IODeviceMemory::withRange(base, kXhciBytes);
    if (mmio) {
        registers = mmio->map(kIOMapAnywhere | kIOMapInhibitCache);
        mmio->release();
    }
    if (!registers) {
        *reason = "Crd boot xHCI MMIO map failed";
        return false;
    }

    // Physical DMA requires the firmware's post-EBS mapping to remain usable.
    // Do not reprogram the SMMU or try a different controller on timeout.
    arena = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,
        static_cast<IOOptionBits>(kIODirectionInOut) | static_cast<IOOptionBits>(kIOMemoryPhysicallyContiguous) |
        static_cast<IOOptionBits>(kIOMapInhibitCache) | static_cast<IOOptionBits>(kIOMemoryMapperNone),
        kArenaBytes, CRD_USB_READ_BYTES);
    if (!arena || arena->prepare() != kIOReturnSuccess) {
        *reason = "Crd boot xHCI DMA allocation failed";
        return false;
    }
    IOByteCount contiguous = 0;
    const uint64_t bus = arena->getPhysicalSegment(0, &contiguous, kIOMemoryMapperNone);
    ioLock = IOLockAlloc();
    if (!bus || bus % CRD_USB_READ_BYTES || contiguous < kArenaBytes || !ioLock) {
        *reason = "Crd boot xHCI DMA arena is not contiguous and aligned";
        return false;
    }
    auto *memory = static_cast<uint8_t *>(arena->getBytesNoCopy());
    printf("Crd USB: pinned DMA=0x%llx size=%u, SMMU unchanged\n",
           (unsigned long long)bus, (unsigned)kArenaBytes);
    const int rc = crd_usb_msc_start(&storage, registers->getVirtualAddress(), (uint32_t)port,
                                     memory, bus, kArenaBytes);
    const auto &x = storage.controller;
    printf("Crd USB: xHCI version=0x%x ports=%u ac64=%u PORTSC=0x%x->0x%x "
           "hc_step=%u bot_step=%u rc=%d events=%llu cc=%u\n",
           x.hciversion, x.max_ports, x.ac64, x.initial_portsc, x.last_portsc, x.stats.init_step,
           storage.step, rc, (unsigned long long)x.stats.events, x.stats.last_completion);
    if (rc) {
        *reason = "Crd boot xHCI or USB mass storage initialization failed";
        return false;
    }
    if (endSector > storage.sectors) {
        xhci_stop(&storage.controller);
        *reason = "Crd USB root extent exceeds the attached disk";
        return false;
    }
    readCache.data = static_cast<uint8_t *>(IOMalloc(4096 * CrdReadCache::slots));
    printf("Crd USB: port speed ID=%u cache KiB=%u burst_out=%u burst_in=%u\n", storage.device.speed,
           readCache.data ? 4u * CrdReadCache::slots : 0u, storage.burst[0], storage.burst[1]);
    storageReady = true;
    printf("Crd USB: boot xHCI ready, %u sectors, root [%llu, %llu) read-only\n",
           storage.sectors, (unsigned long long)firstSector, (unsigned long long)endSector);
    crd_bootlog_start();
    return true;
}

bool crdUsbRootRange(uint64_t *first, uint64_t *last, const char **reason)
{
    if (!storageReady) {
        *reason = "Crd USB root extent is unavailable";
        return false;
    }
    *first = firstSector / kSectorsPerBlock;
    *last = endSector / kSectorsPerBlock - 1;
    return true;
}

IOReturn crdUsbRead4k(uint8_t lun, uint64_t lba, uint32_t blocks, void *buffer)
{
    const uint64_t sector = lba * kSectorsPerBlock;
    const uint64_t count = static_cast<uint64_t>(blocks) * kSectorsPerBlock;
    if (!storageReady || lun || !blocks || !buffer || lba > UINT32_MAX / kSectorsPerBlock ||
        sector < firstSector || sector >= endSector || count > endSector - sector) {
        return kIOReturnBadArgument;
    }
    const uint64_t entered = xhci_now_us();
    IOLockLock(ioLock);
    const uint64_t acquired = xhci_now_us();
    if (!claimBus()) {
        IOLockUnlock(ioLock);
        return kIOReturnBusy;
    }
    auto fetch = [](uint64_t at, uint32_t n) {
        return crd_usb_msc_read(&storage, static_cast<uint32_t>(at * kSectorsPerBlock),
                                 n * kSectorsPerBlock) == 0;
    };
    const uint32_t done = readCache.read(lba, blocks, endSector / kSectorsPerBlock,
                                         static_cast<uint8_t *>(buffer), storage.buffer, fetch);
    const IOReturn result = done == blocks ? kIOReturnSuccess : kIOReturnIOError;
    __atomic_fetch_add(&readCount, 1, __ATOMIC_RELAXED);
    __atomic_fetch_add(&readBytes, done * 4096ULL, __ATOMIC_RELAXED);
    __atomic_fetch_add(&readWait, acquired - entered, __ATOMIC_RELAXED);
    __atomic_fetch_add(&readTime, xhci_now_us() - acquired, __ATOMIC_RELAXED);
    if (result) __atomic_fetch_add(&readErrors, 1, __ATOMIC_RELAXED);
    releaseBus();
    IOLockUnlock(ioLock);
    return result;
}

bool crdUsbLogOpen(uint64_t lba, uint32_t blocks, const uint8_t identity[16])
{
    return storageReady && blocks == CRD_USB_LOG_BLOCKS &&
           crd_usb_msc_open_log(&storage, identity, firstSector, endSector - firstSector, lba) == 0;
}

bool crdUsbLogLock(bool panic)
{
    if (!storage.log_lba) return false;
    // A periodic snapshot can retry on the next tick. Never queue it behind root I/O.
    if (!panic && !IOLockTryLock(ioLock)) return false;
    if (claimBus()) return true;
    if (!panic) IOLockUnlock(ioLock);
    return false;
}

void crdUsbLogUnlock(bool panic)
{
    releaseBus();
    if (!panic) IOLockUnlock(ioLock);
}

bool crdUsbLogRead(uint32_t block, uint8_t *bytes, uint32_t count)
{
    if (!storage.log_lba || !bytes || !crd_log_blocks_valid(block, count) ||
        crd_usb_msc_read(&storage, storage.log_lba + block * kSectorsPerBlock,
                         count * kSectorsPerBlock)) return false;
    memcpy(bytes, storage.buffer, count * 4096);
    return true;
}

bool crdUsbLogWrite(uint32_t block, const uint8_t *bytes, uint32_t count)
{
    if (!storage.log_lba || !bytes || !crd_log_blocks_valid(block, count) ||
        storage.transport_error || storage.link_lost) return false;
    memcpy(storage.buffer, bytes, count * 4096);
    return crd_usb_msc_write_log(&storage, block, count) == 0;
}

bool crdUsbLogSync()
{
    return crd_usb_msc_sync(&storage) == 0;
}

extern "C" {
extern volatile uint64_t ml_cpu_up_processors;
extern volatile uint32_t armcpu_core_timer[12], armcpu_core_sgi[12], armcpu_cpu_init_completed;
extern volatile uint64_t native_data_io_reads, native_data_io_writes, native_ram_block_failures;
}

// rtclock_intr may call before MMIO is available. Collect only architectural
// affinity, without accessing AMU, temperature, power or display registers.
static uint32_t timerMask;

extern "C" void crd_clock_sample(void)
{
    uint64_t id;
    asm volatile("mrs %0, mpidr_el1" : "=r"(id));
    const unsigned cluster = (id >> 16) & 255, core = (id >> 8) & 255;
    if (cluster >= 3 || core >= 4) return;
    const uint32_t bit = 1u << (cluster * 4 + core);
    if (!(__atomic_load_n(&timerMask, __ATOMIC_RELAXED) & bit))
        __atomic_fetch_or(&timerMask, bit, __ATOMIC_RELAXED);
}

void crdSampleReport()
{
    printf("Crd timer: affinity=0x%x CNTFRQ=%u\n",
           __atomic_load_n(&timerMask, __ATOMIC_RELAXED), counterHz());
#define CRD_COUNT(x) static_cast<unsigned long long>(__atomic_load_n(&(x), __ATOMIC_RELAXED))
    unsigned timer = 0, ipi = 0;
    for (unsigned i = 0; i < 12; ++i) {
        if (armcpu_core_timer[i]) timer |= 1u << i;
        if (armcpu_core_sgi[i]) ipi |= 1u << i;
    }
    printf("Crd SMP: up=0x%llx timer=0x%x ipi=0x%x sched=%u\n",
           CRD_COUNT(ml_cpu_up_processors), timer, ipi, armcpu_cpu_init_completed);
    printf("Crd IO: root_reads=%llu bytes=%llu read_us=%llu wait_us=%llu errors=%llu data_reads=%llu writes=%llu failures=%llu\n",
           CRD_COUNT(readCount), CRD_COUNT(readBytes), CRD_COUNT(readTime), CRD_COUNT(readWait),
           CRD_COUNT(readErrors), CRD_COUNT(native_data_io_reads), CRD_COUNT(native_data_io_writes),
           CRD_COUNT(native_ram_block_failures));
    printf("Crd BOT: reads=%llu blocks=%llu ahead=%llu hits=%llu single=%llu full=%llu\n",
           CRD_COUNT(readCache.commands), CRD_COUNT(readCache.fetched),
           CRD_COUNT(readCache.speculative), CRD_COUNT(readCache.hits),
           CRD_COUNT(readCache.singles), CRD_COUNT(readCache.full));
    printf("Crd READ10: cbw_us=%llu payload_us=%llu csw_us=%llu\n",
           CRD_COUNT(storage.read_commands), CRD_COUNT(storage.read_payload), CRD_COUNT(storage.read_status));
#undef CRD_COUNT
}
