/* SPDX-License-Identifier: MIT */
/* The real xHCI and BOT drivers, with a memory-only event ring and fake MMIO.
 * No devices, device files, external media or system disk APIs are used. */
#include "usb_msc.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

enum {
    BASE = 0x10000, OP = BASE + 0x40, PORT2 = OP + 0x410, DB = BASE + 0x800,
    RUNTIME = BASE + 0x1000, POWER = 1 << 9, CSC = 1 << 17, U0 = POWER | (4 << 10) | 3,
    CAPACITY = 200000, ROOT = 2048, SIZE = 65536, LOG = ROOT + SIZE,
};
static struct crd_usb_msc m;
static _Alignas(64) uint8_t dma[1 << 18];
static uint8_t header[CRD_USB_LOG_HEADER], id[16] = {1, 2, 3, 4};
static uint64_t now;
static unsigned reads, writes, commands, writes10, last_lba, last_count;
static unsigned bad_tag;
static uint32_t portsc, runtime = RUNTIME - BASE;

static void put32(uint8_t *p, uint32_t v)
{
    for (unsigned i = 0; i < 4; ++i) p[i] = (uint8_t)(v >> (8 * i));
}

static void make_header(uint32_t root, uint32_t log)
{
    memcpy(header, "CRDLOG01", 8);
    memcpy(header + 8, id, 16);
    put32(header + 24, CRD_USB_LOG_BLOCKS);
    put32(header + 28, CAPACITY);
    put32(header + 32, root);
    put32(header + 36, SIZE);
    put32(header + 40, log);
}

uint64_t xhci_now_us(void) { return ++now; }
void xhci_delay_us(uint64_t n) { now += n; }
uint64_t xhci_rd64(uintptr_t address) { (void)address; assert(0); return 0; }

uint32_t xhci_rd32(uintptr_t address)
{
    ++reads;
    switch (address) {
    case BASE: return 0x01100040;
    case BASE + 4: return (2u << 24) | 8;
    case BASE + 8: return 0;
    case BASE + 0x10: return 1;
    case BASE + 0x14: return DB - BASE;
    case BASE + 0x18: return runtime;
    case PORT2: return portsc;
    default: assert(0 && "unexpected register/port read"); return 0;
    }
}

void xhci_wr64(uintptr_t address, uint64_t value)
{
    (void)value;
    assert(address == RUNTIME + 0x20 + 0x18); /* event dequeue pointer */
}

void xhci_wr32(uintptr_t address, uint32_t value)
{
    ++writes;
    if (address == PORT2) {
        portsc &= ~(value & CSC);
        return;
    }
    assert(address == DB + 4 && (value == m.in_endpoint || value == m.out_endpoint));
    struct xhci *x = &m.controller;
    const struct xhci_ring *ring = &m.device.ep[value];
    const uint8_t *slot = ring->base + (ring->index ? ring->index - 1 : ring->count - 2) * 16;
    const uint32_t len = ((const uint32_t *)slot)[2];
    if (len == 31) {
        assert(value == m.out_endpoint);
        ++commands;
        const uint8_t *cmd = m.command + 15;
        if (cmd[0] == 0x2a) {
            ++writes10;
            last_lba = (uint32_t)cmd[2] << 24 | (uint32_t)cmd[3] << 16 | cmd[4] << 8 | cmd[5];
            last_count = cmd[7] << 8 | cmd[8];
        } else {
            assert(cmd[0] == 0x28 || cmd[0] == 0x35);
        }
    } else if (len == 13) {
        assert(value == m.in_endpoint);
        put32(m.status, 0x53425355);
        put32(m.status + 4, m.tag ^ bad_tag);
    } else if (value == m.in_endpoint) {
        assert(m.command[15] == 0x28 && len == 4096);
        memcpy(m.buffer, header, sizeof(header));
    } else {
        assert(m.command[15] == 0x2a && len == last_count * 512);
    }
    uint32_t *event = (uint32_t *)(x->event + 16 * x->event_index);
    event[0] = (uint32_t)(x->dma_bus_base + (slot - x->dma));
    event[1] = 0;
    event[2] = XHCI_SUCCESS << 24;
    event[3] = (32 << 10) | x->event_cycle;
}

static void test_policy(void)
{
    assert(crd_usb_sid(0xa600000, 1) == 0x1420 && crd_usb_sid(0xa800000, 2) == 0x1460);
    assert(crd_usb_sid(0xa000000, 2) == 0x14a0);
    assert(!crd_usb_sid(0xa200000, 1) && !crd_usb_sid(0xa400000, 2));
    assert(!crd_usb_sid(0, 1) && !crd_usb_sid(0xa000000, 0));
    assert(!crd_usb_sid(0xa000000, 256) && !crd_usb_sid(0x10a000000ULL, 1));
    assert(crd_ticks_us(19200000, 19200000) == 1000000);
    assert(crd_ticks_us(24000024, 24000000) == 1000001);
    assert(crd_ticks_us(240000000000000ULL, 24000000) == 10000000000000ULL);
    assert(!crd_ticks_us(100, 0));
    assert(!crd_usb_extent(0, SIZE, CAPACITY) && !crd_usb_extent(ROOT, 0, CAPACITY));
    assert(!crd_usb_extent(ROOT + 1, SIZE, CAPACITY) && !crd_usb_extent(ROOT, SIZE - 1, CAPACITY));
    assert(!crd_usb_extent(UINT64_MAX - 7, 16, CAPACITY));
    make_header(ROOT, LOG);
    assert(crd_log_header_valid(header, id, CAPACITY, ROOT, SIZE, LOG));
    for (unsigned i = 0; i < sizeof(header); ++i) {
        header[i] ^= 1;
        assert(!crd_log_header_valid(header, id, CAPACITY, ROOT, SIZE, LOG));
        header[i] ^= 1;
    }
    uint8_t empty[16] = {0};
    memset(header + 8, 0, 16);
    assert(!crd_log_header_valid(header, empty, CAPACITY, ROOT, SIZE, LOG));
    make_header(ROOT, LOG - 8);
    assert(!crd_log_header_valid(header, id, CAPACITY, ROOT, SIZE, LOG - 8));
    make_header(ROOT, CAPACITY - 8);
    assert(!crd_log_header_valid(header, id, CAPACITY, ROOT, SIZE, CAPACITY - 8));
}

static void test_controller(void)
{
    struct xhci *x = &m.controller;
    assert(xhci_init(x, BASE, 0, dma, 0x100000, sizeof(dma)) < 0);
    assert(!reads && !writes);
    assert(xhci_init(x, BASE, 3, dma, 0x100000, sizeof(dma)) < 0);
    runtime = 0x8000;
    assert(xhci_init(x, BASE, 2, dma, 0x100000, sizeof(dma)) < 0);
    assert(!writes);
    runtime = RUNTIME - BASE;
    x->ir0 = RUNTIME + 0x20;
    x->event = xhci_alloc(x, XHCI_EVENT_TRBS * 16, 64);
    x->event_cycle = 1;
    portsc = POWER;
    assert(!xhci_wait_port(x, 10)); /* never tries port 1 */
    portsc = U0 | CSC;
    assert(xhci_wait_port(x, 10) == 2);
    assert(xhci_boot_link_valid(x));
}

static void test_log(void)
{
    struct xhci *x = &m.controller;
    m.sectors = CAPACITY;
    m.device.slot = 1;
    m.out_endpoint = 2;
    m.in_endpoint = 3;
    m.command = xhci_alloc(x, 64, 64);
    m.status = xhci_alloc(x, 64, 64);
    m.buffer = xhci_alloc(x, CRD_USB_READ_BYTES, CRD_USB_READ_BYTES);
    for (unsigned dci = 2; dci <= 3; ++dci) {
        struct xhci_ring *ring = &m.device.ep[dci];
        ring->count = XHCI_EP_TRBS;
        ring->base = xhci_alloc(x, 16 * ring->count, 64);
        ring->cycle = 1;
    }
    assert(crd_usb_msc_write_log(&m, 1, 1) < 0 && crd_usb_msc_sync(&m) < 0 && !commands);
    make_header(ROOT, LOG);
    header[8] ^= 1;
    assert(crd_usb_msc_open_log(&m, id, ROOT, SIZE, LOG) < 0 && !m.log_lba);
    assert(crd_usb_msc_write_log(&m, 1, 1) < 0 && !writes10);
    header[8] ^= 1;
    assert(!crd_usb_msc_open_log(&m, id, ROOT, SIZE, LOG));
    assert(crd_usb_msc_write_log(&m, 0, 1) < 0);
    assert(crd_usb_msc_write_log(&m, 1, 0) < 0);
    assert(crd_usb_msc_write_log(&m, 1, 17) < 0);
    assert(crd_usb_msc_write_log(&m, 1026, 2) < 0);
    assert(crd_usb_msc_write_log(&m, UINT32_MAX, 2) < 0 && !writes10);
    assert(!crd_usb_msc_write_log(&m, 1, 16));
    assert(writes10 == 1 && last_lba == LOG + 8 && last_count == 128);
    assert(!crd_usb_msc_write_log(&m, 1026, 1));
    assert(writes10 == 2 && last_lba == LOG + 1026 * 8 && last_count == 8);
    assert(!crd_usb_msc_sync(&m));
    for (unsigned n = 0; n < 80; ++n) assert(!crd_usb_msc_read(&m, ROOT, 8)); /* ring wrap */
    struct crd_usb_msc before_fault = m;
    bad_tag = 1;
    assert(crd_usb_msc_read(&m, ROOT, 8) < 0 && m.transport_error);
    bad_tag = 0;
    assert(crd_usb_msc_write_log(&m, 1, 1) < 0 && writes10 == 2);
    m = before_fault;
    portsc |= CSC;
    assert(crd_usb_msc_write_log(&m, 1, 1) < 0);
    portsc = U0;
    assert(crd_usb_msc_write_log(&m, 1, 1) < 0 && writes10 == 2); /* sticky disconnect */
}

int main(void)
{
    test_policy();
    test_controller();
    test_log();
    puts("CRD USB: route, counter, xHCI bounds, log identity, WRITE(10) limits and disconnect passed");
    return 0;
}
