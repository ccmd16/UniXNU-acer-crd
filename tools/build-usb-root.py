#!/usr/bin/env python3
"""Pack the Crd IPSW's decoded APFS windows into a SHNGROOT image file."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import tomllib


MIB = 1 << 20
BLOCK_SIZE = 512
HEADER_SIZE = 4096
HASH_OFFSET = HEADER_SIZE - 32
WINDOWS = (
    ('OS', 'plain/141-22233-021.dmg', 'os'),
    ('SystemOS', 'plain/141-22145-021.dmg', 'systemos'),
    ('App', 'restore/141-22106-021.dmg', 'app'),
)


def transfer(source, size, target=None):
    digest = hashlib.sha256()
    remaining = size
    while remaining:
        block = source.read(min(8 * MIB, remaining))
        if not block:
            raise ValueError('Short read from a root window')
        if target is not None:
            target.write(block)
        digest.update(block)
        remaining -= len(block)
    return digest.digest()


def build(media, profile, capacity):
    output = media / 'root-windows.img'
    partial = media / 'root-windows.img.partial'
    report = media / 'root-windows.json'
    if any(path.exists() for path in (output, partial, report)):
        raise ValueError('Root image, report, or in-progress output already exists')

    with profile.open('rb') as handle:
        pins = tomllib.load(handle)['root']

    cursor = MIB
    windows = []
    for name, relative, key in WINDOWS:
        path = media / relative
        size = path.stat().st_size
        if not size or size % BLOCK_SIZE:
            raise ValueError(f'{path.name} is not a whole-sector disk image')
        sha256 = bytes.fromhex(pins[f'{key}_image_sha256'])
        windows.append((name, path, cursor, size, sha256, pins[f'{key}_volume_uuid']))
        cursor += (size + MIB - 1) // MIB * MIB
    if cursor > min(capacity, shutil.disk_usage(media).free):
        raise ValueError(f'Root image needs {cursor} bytes of external disk space')

    header = bytearray(HEADER_SIZE)
    struct.pack_into('<8sIIQ', header, 0, b'SHNGROOT', 1, len(windows), cursor)
    for index, (name, _, offset, size, digest, _) in enumerate(windows):
        struct.pack_into('<32sQQII32s40x', header, 24 + 128 * index,
                         name.encode(), offset, size, BLOCK_SIZE, 1, digest)
    header[HASH_OFFSET:] = hashlib.sha256(header[:HASH_OFFSET]).digest()

    with partial.open('xb') as image:
        image.write(header)
        for name, source, offset, size, digest, _ in windows:
            image.seek(offset)
            with source.open('rb') as data:
                if transfer(data, size, image) != digest:
                    raise ValueError(f'{name} does not match the pinned IPSW image digest')
            print(f'Wrote and verified input for {name}', flush=True)
        image.truncate(cursor)
        image.flush()
        os.fsync(image.fileno())

    with partial.open('rb') as image:
        if image.read(HEADER_SIZE) != header:
            raise ValueError('Root manifest readback mismatch')
        for name, _, offset, size, digest, _ in windows:
            image.seek(offset)
            if transfer(image, size) != digest:
                raise ValueError(f'{name} readback SHA-256 mismatch')
            print(f'Read back {name}', flush=True)

    partial.rename(output)
    with report.open('x', encoding='utf-8') as handle:
        json.dump({
            'image': output.name,
            'bytes': cursor,
            'manifest_sha256': header[HASH_OFFSET:].hex(),
            'windows': [dict(name=name, offset=offset, size=size, sha256=digest.hex(), uuid=uuid)
                        for name, _, offset, size, digest, uuid in windows],
        }, handle, indent=2)
        handle.write('\n')
    print(f'Prepared {output} ({cursor} bytes)', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('media', type=Path, help='external directory with plain/ and restore/ inputs')
    parser.add_argument('profile', type=Path, help='resolved macOS profile with the pinned root digests')
    parser.add_argument('--capacity-bytes', type=int, required=True, help='capacity of the target USB partition')
    args = parser.parse_args()
    try:
        build(args.media, args.profile, args.capacity_bytes)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
