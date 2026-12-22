// SPDX-License-Identifier: MIT
#pragma once
#include "CrdDataOverlay.h"
#include "CrdIscSeed.h"

// The empty GPT image is compiled into the kernel. Only writes to the APFS
// partition use a private RAM overlay. This is not SEP-backed storage.
struct CrdIscSeed {
    static constexpr uint64_t bytes = crdIscBytes;
    static constexpr unsigned pages = sizeof(crdIscIndex) / sizeof(crdIscIndex[0]);
    static_assert(bytes == (2ULL << 30) + (2ULL << 20), "ISC geometry");
    static_assert(sizeof(crdIscOffset) / sizeof(uint32_t) == pages + 1, "ISC offsets");
    static_assert(crdIscOffset[pages] == sizeof(crdIscData), "ISC encoded size");
    // Every caller holds windowLock until the returned bytes are copied.
    uint8_t scratch[4096];

    const uint8_t *find(uint64_t index) {
        unsigned left = 0, right = pages;
        while (left < right) {
            const unsigned mid = left + (right - left) / 2;
            if (crdIscIndex[mid] < index) left = mid + 1;
            else right = mid;
        }
        if (left == pages || crdIscIndex[left] != index) return nullptr;
        unsigned at = crdIscOffset[left], pos = 0;
        const unsigned end = crdIscOffset[left + 1];
        if (end > sizeof(crdIscData)) return nullptr;
        while (at < end) {
            const unsigned ctrl = crdIscData[at++];
            const unsigned n = (ctrl & 127) + 1;
            if (n > sizeof(scratch) - pos) return nullptr;
            if (ctrl & 128) {
                if (at == end) return nullptr;
                memset(scratch + pos, crdIscData[at++], n);
            } else {
                if (n > end - at) return nullptr;
                memcpy(scratch + pos, crdIscData + at, n);
                at += n;
            }
            pos += n;
        }
        return pos == sizeof(scratch) ? scratch : nullptr;
    }

    static bool writable(uint64_t offset, uint64_t length) {
        constexpr uint64_t margin = 1ULL << 20;
        return offset >= margin && offset < bytes - margin && length &&
               length <= bytes - margin - offset;
    }
};
