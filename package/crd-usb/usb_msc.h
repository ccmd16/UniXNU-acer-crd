/* SPDX-License-Identifier: MIT */
#pragma once

#include <stdint.h>
#include "xhci.h"

#ifdef __cplusplus
extern "C" {
#endif

#define CRD_USB_SECTOR_BYTES 512u
#define CRD_USB_READ_BYTES   65536u
#define CRD_USB_LOG_BLOCKS   1027u
#define CRD_USB_LOG_HEADER   44u
#define CRD_USB_BLOCK_SECTORS (4096u / CRD_USB_SECTOR_BYTES)

/* DSDT URS0, URS1 and URS2 with matching stream IDs in IORT and Linux.
 * Do not infer which external connector or physical orientation is in use. */
static inline uint32_t crd_usb_sid(uint64_t base, uint64_t port)
{
    if (!port || port > 255) return 0;
    switch (base) {
    case 0x0a600000: return 0x1420;
    case 0x0a800000: return 0x1460;
    case 0x0a000000: return 0x14a0;
    default: return 0;
    }
}

static inline uint64_t crd_ticks_us(uint64_t ticks, uint32_t hz)
{
    if (!hz) return 0;
    return ticks / hz * 1000000u + (ticks % hz) * 1000000u / hz;
}

static inline int crd_usb_extent(uint64_t lba, uint64_t sectors, uint32_t capacity)
{
    return lba && sectors && !((lba | sectors) % CRD_USB_BLOCK_SECTORS) &&
           lba < capacity && sectors <= capacity - lba;
}

static inline int crd_log_blocks_valid(uint32_t block, uint32_t count)
{
    /* Block zero holds the immutable deployment header. */
    return block && count && block < CRD_USB_LOG_BLOCKS && count <= CRD_USB_LOG_BLOCKS - block &&
           count <= CRD_USB_READ_BYTES / 4096;
}

struct crd_usb_msc {
    struct xhci controller;
    struct xhci_device device;
    uint32_t in_endpoint, out_endpoint, tag, sectors, step;
    uint32_t log_lba, link_lost, transport_error;
    uint32_t burst[2];
    uint64_t read_commands, read_payload, read_status;
    uint8_t *command, *status, *buffer;
};

int crd_usb_msc_start(struct crd_usb_msc *msc, uintptr_t mmio, uint32_t port, uint8_t *dma,
                      uint64_t dma_bus, uint64_t dma_size);
int crd_usb_msc_read(struct crd_usb_msc *msc, uint32_t lba, uint32_t sectors);
int crd_log_header_valid(const uint8_t header[CRD_USB_LOG_HEADER], const uint8_t identity[16],
                         uint32_t capacity, uint64_t root, uint64_t root_sectors, uint64_t log);
int crd_usb_msc_open_log(struct crd_usb_msc *msc, const uint8_t identity[16],
                         uint64_t root, uint64_t root_sectors, uint64_t log);
int crd_usb_msc_write_log(struct crd_usb_msc *msc, uint32_t block, uint32_t count);
int crd_usb_msc_sync(struct crd_usb_msc *msc);

#ifdef __cplusplus
}
#endif
