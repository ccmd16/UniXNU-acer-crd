// SPDX-License-Identifier: MIT
#include <cassert>
#include <cstdlib>
#include <cstdio>
#include <cstdint>
#include <cstring>
static void *IOMallocZero(size_t n) { return calloc(1, n); }
static void IOFree(void *p, size_t) { free(p); }
#include "CrdIsc.h"

struct Buffer {
    uint8_t data[512] = {};
    size_t readBytes(size_t at, void *p, size_t n) { memcpy(p, data + at, n); return n; }
    size_t writeBytes(size_t at, const void *p, size_t n) { memcpy(data + at, p, n); return n; }
};

int main(int argc, char **argv) {
    CrdIscSeed seed;
    if (argc == 2) {
        auto *file = fopen(argv[1], "rb");
        assert(file);
        uint8_t raw[4096];
        for (unsigned i = 0; i < seed.pages; ++i) {
            assert(!fseek(file, static_cast<long>(crdIscIndex[i]) * 4096L, SEEK_SET));
            assert(fread(raw, 1, sizeof(raw), file) == sizeof(raw));
            const auto *decoded = seed.find(crdIscIndex[i]);
            assert(decoded && !memcmp(raw, decoded, sizeof(raw)));
        }
        assert(!fclose(file));
        puts("ISC nonzero pages match formatter output");
    }
    CrdDataOverlay cow;
    bool oom = false;
    Buffer io;
    constexpr uint64_t first = 1 << 20, end = seed.bytes - first;
    assert(!seed.writable(first - 512, 512) && !seed.writable(end - 512, 1024));
    assert(seed.writable(end - 512, 512) && !seed.writable(first, UINT64_MAX));
    assert(!seed.find(seed.bytes / 4096));
    assert(cow.transfer(seed, &io, false, 512, 512, oom) == 512 && !memcmp(io.data, "EFI PART", 8));
    assert(cow.transfer(seed, &io, false, seed.bytes - 512, 512, oom) == 512 && !memcmp(io.data, "EFI PART", 8));
    assert(cow.transfer(seed, &io, false, first, 512, oom) == 512 && !memcmp(io.data + 32, "NXSB", 4));
    io.data[32] = 'X';
    assert(cow.transfer(seed, &io, true, first, 512, oom) == 512);
    io.data[32] = 0;
    assert(cow.transfer(seed, &io, false, first, 512, oom) == 512 && io.data[32] == 'X');
    assert(seed.find(first / 4096)[32] == 'N');
    cow.clear();
}
