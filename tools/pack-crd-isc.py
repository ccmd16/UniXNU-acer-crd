#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Package only a freshly formatted empty test ISC. No Apple disk input."""
import hashlib
import json
import mmap
from pathlib import Path
import struct
import sys
import uuid
import zlib

BLOCK = 4096
START = 1 << 20
SIZE = 2 << 30
TOTAL = SIZE + 2 * START
TYPE = uuid.UUID('69646961-6700-11aa-aa11-00306543ecac')
EXPECTED = {'SHENG-xART': 256, 'SHENG-Preboot': 16, 'SHENG-Hardware': 320}


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def validate_gpt(raw):
    end = TOTAL // 512 - 1
    table = raw[1024:17408]
    check(len(raw) == TOTAL and raw[510:512] == b'\x55\xaa' and
          table == raw[-16896:-512] and not any(table[128:]), 'GPT extent or mirror')
    for lba, other, entries in ((1, end, 2), (end, 1, end - 32)):
        h = bytearray(raw[lba * 512:lba * 512 + 92])
        crc, = struct.unpack_from('<I', h, 16)
        struct.pack_into('<I', h, 16, 0)
        check(h[:8] == b'EFI PART' and zlib.crc32(h) == crc and
              struct.unpack_from('<QQ', h, 24) == (lba, other) and
              struct.unpack_from('<QIII', h, 72) == (entries, 128, 128, zlib.crc32(table)), 'GPT CRC')
    check(table[:16] == TYPE.bytes_le and struct.unpack_from('<QQ', table, 32) ==
          (START // 512, (START + SIZE) // 512 - 1), 'unexpected ISC partition')


def validate(raw, info):
    validate_gpt(raw)
    check(info['schema'] == 'sheng-qemu-isc-v1' and info['roles'] == EXPECTED and
          info['sep_trusted_storage'] is False and info['bytes'] == TOTAL and
          info['sha256'] == hashlib.sha256(raw).hexdigest(), 'ISC format report')
    check(raw[START + 32:START + 36] == b'NXSB' and
          struct.unpack_from('<IQ', raw, START + 36) == (BLOCK, SIZE // BLOCK), 'APFS geometry')
    seen = {}
    for item in info['superblocks']:
        off = item['offset']
        check(0 <= off <= SIZE - BLOCK and off % BLOCK == 0, 'APSB offset')
        page = raw[START + off:START + off + BLOCK]
        name = page[704:960].split(b'\0')[0].decode('ascii')
        role, = struct.unpack_from('<H', page, 964)
        ident = uuid.UUID(bytes=page[240:256])
        check(page[32:36] == b'APSB' and name == item['name'] and role == EXPECTED[name] and
              ident.int and ident == uuid.UUID(info['volumes'][name]) and
              not any(page[184:224]), 'unexpected ISC role, identity or nonempty volume')
        seen[name] = ident
    check(set(seen) == set(EXPECTED) and len(set(seen.values())) == 3, 'incomplete ISC roles')


def sparse(raw):
    zero = bytes(BLOCK)
    for at in range(0, len(raw), BLOCK):
        data = raw[at:at + BLOCK]
        if data != zero:
            yield at // BLOCK, data


def encode(page):
    # One control byte: low 7 bits store length minus one. High bit means
    # repeat the next byte. Literal spans and runs never cross a page.
    result = bytearray()
    literals = bytearray()

    def flush():
        if literals:
            result.append(len(literals) - 1)
            result.extend(literals)
            literals.clear()

    i = 0
    while i < len(page):
        n = 1
        while n < 128 and i + n < len(page) and page[i + n] == page[i]:
            n += 1
        if n >= 3:
            flush()
            result.extend((128 + n - 1, page[i]))
            i += n
        else:
            literals.append(page[i])
            if len(literals) == 128:
                flush()
            i += 1
    flush()
    return result


def write_header(pages, dest):
    offsets = [0]
    encoded = bytearray()
    for _, page in pages:
        encoded.extend(encode(page))
        offsets.append(len(encoded))
    check(len(encoded) <= 128 * 1024, 'compressed ISC exceeds prelink budget')
    with dest.open('w', encoding='ascii') as h:
        h.write('static constexpr uint64_t crdIscBytes = %dULL;\n' % TOTAL)
        for name, values in [('Index', [i for i, _ in pages]), ('Offset', offsets)]:
            h.write('static constexpr uint32_t crdIsc%s[] = {' % name)
            h.write(','.join(map(str, values)) + '};\n')
        h.write('static const uint8_t crdIscData[] = {\n')
        for i in range(0, len(encoded), 48):
            h.write(','.join(map(str, encoded[i:i + 48])) + ',\n')
        h.write('};\n')
    print('Crd ISC encoded bytes', len(encoded))


def generate(directory, dest):
    info = json.loads((directory / 'isc.json').read_text())
    with (directory / 'isc.raw').open('rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as disk:
        validate(disk, info)
        pages = list(sparse(disk))
        check(0 < len(pages) <= 3072, 'ISC seed exceeds kernel payload budget')
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_header(pages, dest)
    print('Crd ISC verified GPT, xART, Preboot, Hardware. Sparse pages', len(pages))


if __name__ == '__main__':
    generate(Path(sys.argv[1]), Path(sys.argv[2]))
