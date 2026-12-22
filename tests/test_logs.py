import runpy
import struct
import sys
import tomllib
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from crd_contract import checked_args, media_binding, BLOCK, LOG_BLOCKS, ROUTE_SPACE

reader = runpy.run_path(str(ROOT / "tools/read-crd-boot-log.py"))["read_log"]
base = " ".join(tomllib.loads((ROOT/"board.toml").read_text())["payload"]["kernel_args"])
base += " native-source-storage=1 crd-usb-root=1"
layout = (40000000, 2048, 32000000, 35000000, bytes(range(16)))


class BootLogTests(unittest.TestCase):
    def test_binding(self):
        line, raw = media_binding(base, *layout)
        self.assertLessEqual(len(line) + ROUTE_SPACE, 1023)
        self.assertEqual(len(raw), 4206592)
        self.assertEqual(struct.unpack_from("<8s16s5I", raw),
                         (b"CRDLOG01", layout[-1], LOG_BLOCKS, *layout[:-1]))
        with self.assertRaisesRegex(ValueError, "No committed"):
            reader(raw)

    def test_bounds(self):
        for i, value in ((0, 35000000), (1, 2049), (2, 0), (3, 4096), (4, bytes(16))):
            invalid = list(layout)
            invalid[i] = value
            with self.assertRaises(ValueError):
                media_binding(base, *invalid)
        for suffix in (" crd-port=1", " crd-xhci=0xa000000", " -v", " " + "a" * 840, " \n"):
            with self.assertRaises(ValueError):
                checked_args(base + suffix)

    def test_recover_previous_snapshot(self):
        raw = bytearray(media_binding(base, *layout)[1])
        for i, data in enumerate((b"start\n", b"panic\n")):
            at = BLOCK * (1 + i * 513)
            struct.pack_into("<8sQQIIII", raw, at, b"CRDSNP01", 1+i, len(data), len(data), zlib.crc32(data), i, 0)
            raw[at+BLOCK:at+BLOCK+len(data)] = data
        self.assertEqual(reader(raw), (2, 1, b"panic\n"))
        raw[at+BLOCK] ^= 1
        self.assertEqual(reader(raw), (1, 0, b"start\n"))
        raw[2*BLOCK] ^= 1
        with self.assertRaisesRegex(ValueError, "No committed"):
            reader(raw)
