// SPDX-License-Identifier: MIT
#pragma once

// Caller holds the transport lock. The signed window reader still verifies
// every requested block, including cache hits, before returning it to APFS.
struct CrdReadCache {
    static constexpr unsigned slots = 4096, ways = 4, sets = slots / ways, streams = 32;
    uint8_t *data;
    uint64_t tags[slots]; // absolute 4 KiB LBA plus one
    uint8_t victim[sets];
    uint64_t next[streams];
    unsigned cursor;
    uint64_t hits, fetched, commands, speculative, singles, full;

    unsigned find(uint64_t block) const {
        const unsigned first = (block % sets) * ways;
        for (unsigned i = first; i < first + ways; ++i)
            if (tags[i] == block + 1) return i;
        return slots;
    }

    unsigned insert(uint64_t block) {
        const unsigned set = block % sets;
        return set * ways + (victim[set]++ % ways);
    }

    template<class Fetch>
    uint32_t read(uint64_t block, uint32_t count, uint64_t limit, uint8_t *out,
                  const uint8_t *dma, Fetch fetch) {
        if (!count || block >= limit || count > limit - block) return 0;
        unsigned lane = 0;
        while (lane < streams && next[lane] != block) ++lane;
        const bool forward = lane < streams;
        if (!forward) lane = cursor++ % streams;
        uint32_t done = 0;
        while (done < count) {
            const uint64_t at = block + done;
            const unsigned slot = data ? find(at) : slots;
            if (slot != slots) {
                __builtin_memcpy(out + done * 4096ULL, data + slot * 4096, 4096);
                ++done;
                __atomic_fetch_add(&hits, 1, __ATOMIC_RELAXED);
                continue;
            }
            uint32_t need = count - done < 16 ? count - done : 16;
            // A mixed demand must not pull the cached tail over BOT again.
            if (data) {
                for (uint32_t k = 1; k < need; ++k) {
                    if (find(at + k) != slots) { need = k; break; }
                }
            }
            uint32_t n = need;
            if (data && forward && need < 16) {
                while (n < 16 && n < limit - at && find(at + n) == slots) ++n;
            }
            __atomic_fetch_add(&commands, 1, __ATOMIC_RELAXED);
            if (n == 1) __atomic_fetch_add(&singles, 1, __ATOMIC_RELAXED);
            if (n == 16) __atomic_fetch_add(&full, 1, __ATOMIC_RELAXED);
            if (!fetch(at, n)) return done;
            __atomic_fetch_add(&fetched, n, __ATOMIC_RELAXED);
            __atomic_fetch_add(&speculative, n - need, __ATOMIC_RELAXED);
            __builtin_memcpy(out + done * 4096ULL, dma, need * 4096);
            // Keep small demand blocks and the unused tail. Avoid a second
            // copy of large one-pass reads which would evict metadata.
            if (data) {
                for (unsigned j = need <= 4 ? 0 : need; j < n; ++j) {
                    unsigned index = insert(at + j);
                    __builtin_memcpy(data + index * 4096, dma + j * 4096, 4096);
                    tags[index] = at + j + 1;
                }
            }
            done += need;
        }
        next[lane] = block + done;
        return done;
    }
};
