/* SPDX-License-Identifier: MIT */
/* Polled xHCI host controller driver from Snapintosh-X1E a33e9de7dcdf7f6b5615c5b37a60a2cfacfb90a8 q1n1/platform/uefi.
 *
 * CRD supports a single directly attached BOT device. Firmware identifies the
 * boot controller and port. Never switch to another connected port on failure.
 *
 * The platform supplies a coherent DMA arena with separate CPU and bus addresses.
 */
#pragma once
#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

#define XHCI_CMD_TRBS 64          /* including the Link TRB that closes the ring */
#define XHCI_EVENT_TRBS 64        /* no Link TRB: the ERST segment size wraps it */
#define XHCI_EP_TRBS 64
#define XHCI_TRB_SIZE 16
#define XHCI_MAX_DCI 32           /* endpoint context indices 0 through 31 */
#define XHCI_DEFERRED 32          /* events held aside while another is awaited */

/* Completion codes worth naming. */
#define XHCI_SUCCESS 1
#define XHCI_SHORT_PACKET 13

struct xhci_ring {
    uint8_t *base;
    uint32_t count, index, cycle;
};

struct xhci_device {
    uint32_t slot, packet0, port, speed;
    uint8_t *device_context, *input_context;
    struct xhci_ring ep[XHCI_MAX_DCI];
    uint64_t pending[XHCI_MAX_DCI];   /* outstanding TRB address, 0 = idle */
};

struct xhci_stats {
    uint64_t commands, command_failures, transfers, transfer_failures, events;
    uint64_t rx_bytes, tx_bytes, port_changes, stalls;
    uint32_t last_completion, last_port, init_step;
};

/* An event pulled off the ring that the current waiter did not ask for. */
struct xhci_event {
    uint64_t parameter;
    uint32_t status, control, type, code;
};

struct xhci {
    uintptr_t base, op, runtime, db, ir0;
    uint32_t caplength, hciversion, max_slots, max_ports, context_size;
    uint32_t page_size, scratchpads, ac64, boot_port;
    uint32_t initial_portsc, last_portsc;
    uint8_t *dma;
    uint64_t dma_bus_base, dma_size, dma_used;
    uint64_t *dcbaa;
    uint8_t *scratch_array;
    struct xhci_ring cmd;
    uint8_t *event;
    uint32_t event_index, event_cycle;
    uint8_t *erst;
    /* Waiting on one completion must not discard the others: a bulk transfer
     * can finish while a command is outstanding. Unmatched events land here
     * and the next waiter checks the cache before it polls again. */
    struct xhci_event deferred[XHCI_DEFERRED];
    uint32_t deferred_count;
    struct xhci_stats stats;
};

/* Bring the controller up: reset, rings, scratchpad, run. The arena must be
 * one coherent DMA region; the bus base is independent of the CPU mapping. */
int xhci_init(struct xhci *x, uintptr_t base, uint32_t boot_port,
              uint8_t *dma, uint64_t dma_bus_base, uint64_t dma_size);
void xhci_stop(struct xhci *x);

/* Poll the event ring. Returns 1 and fills `event` when one was waiting. */
int xhci_poll(struct xhci *x, struct xhci_event *event);

/* Wait for the boot port only. Return 0 on failure. */
uint32_t xhci_wait_port(struct xhci *x, uint32_t timeout_ms);
int xhci_boot_link_valid(struct xhci *x);

/* Enable a slot, build the contexts, and address the device on `port`. */
int xhci_address_device(struct xhci *x, struct xhci_device *d, uint32_t port);
int xhci_configure_endpoints(struct xhci *x, struct xhci_device *d,
                             const uint32_t *dci, const uint32_t *type,
                             const uint32_t *packet, const uint32_t *burst, uint32_t count);

/* Control transfer on EP0. `length` bytes move through `buffer`, which must be
 * in the coherent DMA arena. Returns the byte count, or negative on failure. */
int xhci_control(struct xhci *x, struct xhci_device *d, uint32_t request_type,
                 uint32_t request, uint32_t value, uint32_t index,
                 uint8_t *buffer, uint32_t length, uint32_t timeout_ms);

/* Bulk endpoints. `xhci_post` queues one TRB; `xhci_reap` returns the byte
 * count when it completes, 0 while it is still outstanding, negative on error.
 * Splitting them is what lets one bulk IN stay parked across poll cycles. */
int xhci_post(struct xhci *x, struct xhci_device *d, uint32_t dci,
              uint8_t *buffer, uint32_t length);
int xhci_reap(struct xhci *x, struct xhci_device *d, uint32_t dci, uint32_t length);

/* Is the controller out of reset and running? Used to decide whether a stage
 * can adopt a link a previous one left up, instead of resetting it. */
int xhci_running(struct xhci *x);

/* Carve coherent DMA out of the arena; returns NULL when it is full. */
uint8_t *xhci_alloc(struct xhci *x, uint64_t size, uint64_t alignment);

/* Platform hooks, supplied by the payload or by the native test harness. */
uint32_t xhci_rd32(uintptr_t address);
void xhci_wr32(uintptr_t address, uint32_t value);
uint64_t xhci_rd64(uintptr_t address);
void xhci_wr64(uintptr_t address, uint64_t value);
void xhci_delay_us(uint64_t microseconds);
uint64_t xhci_now_us(void);

#ifdef __cplusplus
}
#endif
