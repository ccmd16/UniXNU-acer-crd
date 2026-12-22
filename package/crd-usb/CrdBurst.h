/* SPDX-License-Identifier: MIT */
#pragma once
#include <stdint.h>

/* Only the companion immediately following this bulk endpoint belongs to it.
 * The xHC field uses the same zero-based encoding as USB bMaxBurst. */
static inline uint32_t crdBulkBurst(const uint8_t *p, uint32_t remaining,
                                     uint32_t speed, uint32_t max_packet)
{
    if (speed < 4 || max_packet != 1024 || remaining < 6 || p[0] != 6 ||
        p[1] != 0x30 || p[2] > 15) return 0;
    return p[2];
}
