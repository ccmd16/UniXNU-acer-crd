"""Public test fixtures are synthetic. No capture is required."""

import json
import re
import struct
import tomllib
import unittest

from tools import probe_crd as probe


def table(sig, body=b""):
    data = bytearray(36)
    data.extend(body)
    struct.pack_into("<4sI", data, 0, sig, len(data))
    data[9] = -sum(data) & 255
    return data


class FirmwareTests(unittest.TestCase):
    def test_board_matches_capture(self):
        root = probe.REPORT.parents[1]
        data = json.loads(probe.REPORT.read_bytes())
        board = tomllib.loads((root / "board.toml").read_text(encoding="utf-8"))
        info = board["adt"]["chosen"]["crd-info"]
        self.assertEqual(info["string"]["panel"], data["panel"]["id"])
        self.assertEqual(info["string"]["display-path"], "firmware-gop")
        self.assertEqual(info["u32"]["installed-mib"] << 20, data["memory"]["installed_bytes"])
        self.assertEqual(info["u32"]["apps-smmu-base"], data["smmu"]["apps_smmu"]["base"])
        self.assertEqual(info["u32"]["i2c1-base"], data["input"]["I2C1"]["base"])
        self.assertEqual(int(board["payload"]["dram_size"], 0), data["memory"]["installed_bytes"])
        for name, rec in data["usb"].items():
            key = name.lower() + "-base"
            if rec["dma_match"]:
                self.assertEqual(info["u32"][key], rec["base"])
            else:
                self.assertNotIn(key, info["u32"])

        tree = (root / "dts" / "acer_crd.dts").read_text(encoding="utf-8")
        hi, lo, shi, slo = probe.reg(probe.dt_node(tree, "memory@80000000"))
        self.assertEqual((hi << 32) | lo, data["memory"]["base"])
        self.assertEqual((shi << 32) | slo, data["memory"]["installed_bytes"])
        self.assertIn('method = "smc"', probe.dt_node(tree, "psci"))
        cpus = re.findall(r"^\s*(cpu\d+): cpu@", tree, re.M)
        self.assertEqual([probe.reg(probe.dt_node(tree, cpu))[1] for cpu in cpus], data["gic"]["mpidr"])
        gic = probe.dt_node(tree, "intc")
        self.assertEqual(probe.reg(gic)[1], data["gic"]["gicd"])
        ranges = re.findall(r"<(?:0x)?0 (0x\w+) (?:0x)?0 (0x\w+)>", gic)
        base, size = (int(v, 0) for v in ranges[1])
        stride = int(probe.match(r"redistributor-stride = <\S+ (0x\w+)>", gic), 0)
        self.assertEqual(list(range(base, base + size, stride)), data["gic"]["gicr"])

    def test_reject_bad_header_length_and_checksum(self):
        raw = table(b"GTDT", bytes(52))
        self.assertEqual(probe.acpi(raw, "GTDT"), raw)
        with self.assertRaises(ValueError):
            probe.acpi(raw, "APIC")
        with self.assertRaises(ValueError):
            probe.acpi(raw[:-1], "GTDT")
        raw[-1] ^= 1
        with self.assertRaises(ValueError):
            probe.acpi(raw, "GTDT")

    def test_madt_skips_disabled_cpus_and_rejects_zero_length(self):
        gicc = bytearray(80)
        gicc[:2] = bytes((11, 80))
        struct.pack_into("<QQ", gicc, 60, 0x17080000, 0x10200)
        raw = table(b"APIC", bytes(8) + gicc)
        self.assertEqual(probe.madt(raw)["mpidr"], [])
        gicc[12] = 1
        self.assertEqual(probe.madt(table(b"APIC", bytes(8) + gicc))["mpidr"], [0x10200])
        raw[45] = 0
        with self.assertRaises(ValueError):
            probe.madt(raw)

    def test_iort_follows_output_reference(self):
        # Named component, immediately followed by its target SMMUv2.
        named = bytearray(60)
        struct.pack_into("<BHBIII", named, 0, 1, len(named), 0, 0, 1, 40)
        named[29:39] = b"\\_SB.URS1\0"
        struct.pack_into("<5I", named, 40, 0, 0, 0x1460, 48 + len(named), 0)
        smmu = bytearray(76)
        struct.pack_into("<BH", smmu, 0, 3, len(smmu))
        struct.pack_into("<QQ", smmu, 16, 0x15000000, 0x100000)
        struct.pack_into("<III", smmu, 40, 60, 0, 76)
        header = struct.pack("<3I", 2, 48, 0)
        _, streams = probe.iort(table(b"IORT", header + named + smmu))
        self.assertEqual(streams, {"URS1": (0x1460, 0x15000000)})
        named[52] ^= 1
        with self.assertRaisesRegex(ValueError, "dangling"):
            probe.iort(table(b"IORT", header + named + smmu))

    def test_edid_declared_blocks_and_zero_padding(self):
        raw = bytearray(384)
        raw[:12] = bytes.fromhex("00 ff ff ff ff ff ff 00 09 e5 92 0a")
        raw[54:62] = bytes.fromhex("60 d2 00 a0 a0 40 32 60")
        raw[126] = 1
        raw[127] = -sum(raw) & 255
        raw[128], raw[255] = 0x70, 0x90
        panel = probe.edid(raw)
        self.assertEqual(panel["id"], "BOE0A92")
        self.assertEqual(panel["timings"][0]["refresh_hz"], 120)
        self.assertEqual(panel["zero_padding"], 128)
        for offset in (54, 129, 260):
            bad = raw.copy()
            bad[offset] ^= 1
            with self.assertRaises(ValueError):
                probe.edid(bad)
        with self.assertRaises(ValueError):
            probe.edid(raw[:128])

    def test_type19_end_is_inclusive_and_must_match_type17(self):
        mem = bytearray(16)
        mem[:2] = bytes((17, 14))
        struct.pack_into("<H", mem, 12, 16384)
        addr = bytearray(33)
        addr[:2] = bytes((19, 31))
        addr[4:12] = b"\xff" * 8
        struct.pack_into("<QQ", addr, 15, 0x80000000, 0x47fffffff)
        raw = bytearray(struct.pack("<II", 0, len(mem) + len(addr))) + mem + addr
        self.assertEqual(probe.smbios(raw)["end_exclusive"], 0x480000000)
        raw[-10] ^= 1
        with self.assertRaisesRegex(ValueError, "disagreement"):
            probe.smbios(raw)

    def test_sanitized_contract_and_negative_controls(self):
        data = json.loads(probe.REPORT.read_bytes())
        probe.validate(data)
        for record, key, bad in (
            (data["memory"], "installed_bytes", 32 << 30),
            (data["gic"], "mpidr", [0]),
            (data["usb"]["URS1"], "iort_sid", 0x1420),
            (data["usb"]["USB4"], "dma_match", True),
            (data["panel"], "id", "UNKNOWN"),
            (data["input"]["TCPD"], "address", 0x15),
        ):
            with self.subTest(key=key):
                old, record[key] = record[key], bad
                with self.assertRaises(ValueError):
                    probe.validate(data)
                record[key] = old


if __name__ == "__main__":
    unittest.main()
