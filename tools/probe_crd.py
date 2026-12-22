#!/usr/bin/env python3
"""Reproduce the public CRD facts from local files. Never enumerate live devices."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile


REPORT = Path(__file__).resolve().parents[1] / "hardware" / "crd.json"
# arch/arm64/boot/dts/qcom at torvalds/linux v6.18, LF bytes.
LINUX = {
    "x1e80100-crd.dts": "c260a8644453ea397014abe3d8d9a698cd5f9a56c52236ec47c3c6c582a732bb",
    "x1e80100.dtsi": "95ab9c719bffac58a8708b3362601ac0f1040c252e8179ef3ad140cabca594b5",
    "x1-crd.dtsi": "9ab3341c7712fef4295bdccdb6b70bc6957cb25936c32dd6d97c0335134fc691",
}
USB_NAMES = ("URS0", "URS1", "URS2", "USB3", "USB4")


def require(test, message):
    if not test:
        raise ValueError(message)


def match(pattern, text):
    found = re.search(pattern, text, re.M | re.S)
    require(found, f"missing expected declaration: {pattern}")
    return found[1]


def u(data, offset, width=4):
    require(0 <= offset <= len(data) - width, "truncated structure")
    return int.from_bytes(data[offset:offset + width], "little")


def acpi(data, sig):
    require(len(data) >= 36 and data[:4] == sig.encode(), f"{sig} header")
    require(len(data) == u(data, 4) and sum(data) % 256 == 0, f"{sig} length/checksum")
    return data


def madt(data):
    gic = {"mpidr": [], "gicr": []}
    off = 44
    while off < len(data):
        kind, length = struct.unpack_from("BB", data, off)
        require(2 <= length <= len(data) - off, "MADT entry size")
        entry = data[off:off + length]
        if kind == 11 and u(entry, 12) & 1:
            gic["mpidr"].append(u(entry, 68, 8))
            gic["gicr"].append(u(entry, 60, 8))
        elif kind == 12:
            gic.update(gicd=u(entry, 8, 8), version=u(entry, 20, 1))
        elif kind == 15:
            gic["its"] = u(entry, 8, 8)
        off += length
    return gic


def iort(data):
    count, off = struct.unpack_from("<II", data, 36)
    require(48 <= off < len(data), "IORT node offset")
    nodes, smmus, streams = {}, {}, {}
    for _ in range(count):
        length = u(data, off + 1, 2)
        require(16 <= length <= len(data) - off, "IORT node size")
        node = nodes[off] = data[off:off + length]
        if node[0] == 3:  # ARM SMMUv1/v2
            global_off, n, contexts = struct.unpack_from("<III", node, 40)
            require(contexts + n * 8 <= length, "IORT context interrupt array")
            smmus[u(node, 16, 8)] = {
                "size": u(node, 24, 8), "global": u(node, global_off),
                "context_irqs": [u(node, contexts + 8 * i) for i in range(n)],
            }
        if node[0] == 4:
            smmus[u(node, 16, 8)] = {"v3_irqs": [u(node, i) for i in (44, 52, 56)]}
        off += length
    require(off == len(data), "IORT node count")
    for node in nodes.values():
        n, start = struct.unpack_from("<II", node, 8)
        require(start + 20 * n <= len(node), "IORT mapping array")
        for i in range(n):
            _, span, sid, ref, _ = struct.unpack_from("<5I", node, start + 20 * i)
            require(ref in nodes, "IORT dangling reference")
            if node[0] == 1:
                name = node[29:start].split(b"\0")[0].decode("ascii")
                if name in (r"\_SB." + dev for dev in USB_NAMES):
                    require(n == 1 and span == 0 and nodes[ref][0] == 3, "IORT USB mapping")
                    streams[name[5:]] = (sid, u(nodes[ref], 16, 8))
    return smmus, streams


def dbg2(data):
    off, count = struct.unpack_from("<II", data, 36)
    ports = {}
    for _ in range(count):
        size, n, length, start = struct.unpack_from("<HBHH", data, off + 1)
        require(22 <= size <= len(data) - off, "DBG2 device length")
        device = data[off:off + size]
        path = device[start:start + length].rstrip(b"\0").decode("ascii")
        gas = u(device, 18, 2)
        for i in range(n):
            addr = u(device, gas + 12 * i + 4, 8)
            require(ports.setdefault(path, addr) == addr, "DBG2 inconsistent device address")
        off += size
    return ports


def smbios(data):
    require(len(data) == 8 + u(data, 4), "RawSMBIOSData size")
    off, total, ranges = 8, 0, []
    while off < len(data):
        kind, size = struct.unpack_from("BB", data, off)
        require(4 <= size <= len(data) - off, "SMBIOS structure size")
        entry = data[off:off + size]
        if kind == 17:
            mib = u(entry, 12, 2)
            require(0 < mib < 0x7fff, "unexpected Type 17 capacity encoding")
            total += mib << 20
        if kind == 19:
            require(u(entry, 4, 8) == 0xffffffffffffffff, "expected extended Type 19 range")
            ranges.append((u(entry, 15, 8), u(entry, 23, 8) + 1))
        off = data.index(b"\0\0", off + size) + 2
    (base, end), = ranges
    require(end - base == total, "SMBIOS Type 17/19 disagreement")
    return {"installed_bytes": total, "base": base, "end_exclusive": end}


def edid(data):
    require(data[:8] == b"\x00" + b"\xff" * 6 + b"\x00" and len(data) >= 128, "EDID header")
    used = 128 * (1 + data[126])
    require(used <= len(data) and not any(data[used:]), "EDID extension count/padding")
    for off in range(0, used, 128):
        require(sum(data[off:off + 128]) % 256 == 0, "EDID checksum")
    word = int.from_bytes(data[8:10], "big")
    vendor = "".join(chr(64 + ((word >> shift) & 31)) for shift in (10, 5, 0))
    modes = []
    for off in range(54, 126, 18):
        d = data[off:off + 18]
        khz = u(d, 0, 2) * 10
        if not khz:
            continue
        w, h = d[2] + ((d[4] >> 4) << 8), d[5] + ((d[7] >> 4) << 8)
        ht, vt = w + d[3] + ((d[4] & 15) << 8), h + d[6] + ((d[7] & 15) << 8)
        require(w and h and not d[17] & 128, "expected progressive DTD")
        modes.append(dict(width=w, height=h, htotal=ht, vtotal=vt, clock_khz=khz,
                          refresh_hz=round(khz * 1000 / (ht * vt), 3)))
    return {"id": f"{vendor}{u(data, 10, 2):04X}", "timings": modes,
            "declared_bytes": used, "zero_padding": len(data) - used}


def disassemble(data, iasl):
    # ACPICA writes next to its input. Keep the original capture read-only.
    with tempfile.TemporaryDirectory() as work:
        (Path(work) / "dsdt.aml").write_bytes(data)
        subprocess.run([iasl, "-d", "dsdt.aml"], cwd=work, stdout=subprocess.PIPE, check=True)
        text = (Path(work) / "dsdt.dsl").read_text(encoding="ascii", errors="replace")
    return re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)


def device(asl, label):
    block = re.search(r"^([ \t]*)Device \(" + label + r"\)\s*\{(.*?)^\1\}", asl, re.M | re.S)
    require(block, f"missing DSDT {label}")
    return block[2]


def parse_asl(asl):
    records = {}
    for name in (*USB_NAMES, "I2C1", "UARD", "ECKB", "TCPD"):
        body = device(asl, name)
        rec = records[name] = {"hid": match(r'Name \(_HID, "([A-Z0-9]{8})"', body)}
        if name in ("ECKB", "TCPD"):
            require("PNP0C50" in body and r"\\_SB.I2C1" in body, "unexpected HID bus")
            rec.update(address=int(match(r"I2cSerialBusV2 \((0x\w+),", body), 0),
                       hz=int(match(r"ControllerInitiated, (0x\w+),", body), 0),
                       gio0_raw=int(match(r"GpioInt \(Edge, ActiveLow,.*?GIO0.*?\{\s*(0x\w+)", body), 0))
        else:
            mem = match(r"Memory32Fixed \(ReadWrite,\s*((?:0x\w+,\s*){2})", body)
            rec["base"], rec["length"] = [int(v, 0) for v in mem.split(",")[:2]]
            if name.startswith("URS"):
                body = device(body, "USB" + name[-1])
            rec["gsiv"] = int(match(r"Interrupt \(ResourceConsumer, Level, ActiveHigh,.*?\{\s*(0x\w+)", body), 0)
    return records


def windows(root, records):
    def read(name):
        return (root / name).read_text(encoding="utf-8-sig")

    def rows(name):
        return list(csv.DictReader(read(name).splitlines()))

    summary = read("summary.txt")
    for token in ("SCP_HAMOA", "D0.40.01.05", "X1E78100", "X1-85", "SecureBootUEFI: False"):
        require(token in summary, f"missing {token}")
    resources = rows("pnp-allocated-resources.csv")
    ranges = {int(r["StartHex"], 0): int(r["EndHex"], 0) for r in rows("mmio-ranges.csv")}
    irqs = {int(r["IRQNumber"]) for r in rows("irq-resources.csv")}
    devices = {r["DeviceID"]: r for r in json.loads(read("all-pnp-devices.json"))}
    details = json.loads(read("key-pnp-details.json"))
    signed = {r["DeviceID"] for r in rows("board-drivers.csv")}
    for name, rec in records.items():
        path = f"ACPI(_SB_)#ACPI({name})"
        instance, = [r["InstanceId"] for r in details if
                     path in (r["Properties"].get("DEVPKEY_Device_LocationPaths") or [])]
        require(instance.split("\\")[1] == rec["hid"] and devices[instance]["Status"] == "OK",
                f"Windows PnP identity/status: {name}")
        selected = [r["Resource"] for r in resources if r["Device"] == instance]
        if "base" in rec:
            base = rec["base"]
            require(ranges[base] + 1 == base + rec["length"] and
                    f"Win32_DeviceMemoryAddress (StartingAddress = {base})" in selected, f"{name} MMIO")
            # Windows reports only the parent MMIO for dual-role ports.
            if not name.startswith("URS"):
                irq = rec["gsiv"]
                require(irq in irqs and f"Win32_IRQResource (IRQNumber = {irq})" in selected, f"{name} IRQ")
        else:
            require(instance in signed and devices[instance]["Service"] == "hidi2c", "I2C HID binding")
            irq = int(match(r"IRQNumber = (\d+)", "\n".join(selected)))
            require(irq in irqs, "missing Windows HID IRQ")
            rec["windows_irq"] = irq
    return int(match(r"^TotalPhysicalMemory\s*:\s*(\d+)", summary))


def dt_node(text, name):
    block = re.search(r"^([ \t]*)" + re.escape(name) + r"(?:\s*\{|:[^{}\n]*\{)(.*?)^\1\};",
                      text, re.S | re.M)
    require(block, f"missing DTS node {name}")
    return block[2]


def reg(body):
    return [int(v, 0) for v in match(r"reg = <([^>]+)>", body).split()]


def spi(body):
    return [int(v) + 32 for v in re.findall(r"GIC_SPI (\d+)", body)]


def crosscheck(path, facts, smmus, streams, records):
    files = {}
    for name, digest in LINUX.items():
        data = (path / name).read_bytes()
        require(hashlib.sha256(data).hexdigest() == digest, f"Linux v6.18 hash mismatch: {name}")
        files[name] = data.decode()
    top, soc, board = (files[name] for name in LINUX)
    require('"qcom,x1e80100-crd"' in top and all(f'#include "{n}"' in top for n in
            ("x1e80100.dtsi", "x1-crd.dtsi")), "CRD includes")
    require(reg(dt_node(soc, "memory@80000000")) == [0, facts["memory"]["base"], 0, 0], "DRAM")
    require('method = "smc"' in dt_node(soc, "psci") and facts["arm_boot_arch"] == 1, "PSCI")
    gic = facts["gic"]
    require(gic["mpidr"] == [reg(dt_node(soc, f"cpu{i}"))[1] for i in range(12)], "MPIDR")
    intc = dt_node(soc, "intc")
    require(reg(intc)[1] == gic["gicd"] and reg(dt_node(intc, "gic_its"))[1] == gic["its"], "GIC")
    base, size = [int(v, 0) for v in re.findall(r"<0 (0x\w+) 0 (0x\w+)>", intc)[1]]
    require(gic["gicr"] == list(range(base, base + size, size // 12)), "GICR")
    timer = dt_node(soc, "timer")
    require([int(v) + 16 for v in re.findall(r"GIC_PPI (\d+)", timer)] == facts["timer"]["gsiv"], "timer PPI")
    facts["timer"]["linux_polarity"] = re.findall(r"IRQ_TYPE_(\w+)", timer)
    facts["smmu"] = {}
    for name in ("apps_smmu", "adreno_smmu", "pcie_smmu"):
        body = dt_node(soc, name)
        _, base, _, size = reg(body)
        node = smmus[base]
        irqs = spi(body)
        if "v3_irqs" in node:
            require(node["v3_irqs"] == irqs, "SMMUv3 IRQs")
        else:
            require(node["size"] == size and irqs == [node["global"], *node["context_irqs"]],
                    f"{name} size/IRQ list")
        facts["smmu"][name] = {"base": base, "linux_size": size, "matched_irqs": len(irqs)}
    for name in USB_NAMES:
        rec = records[name]
        label, = re.findall(r"(\w+_dwc3): usb@%x \{" % rec["base"], soc)
        body = dt_node(soc, label)
        require(reg(body)[1] == rec["base"] and spi(body)[0] == rec["gsiv"], f"{name} base/GSIV")
        sid = int(match(r"iommus = <&apps_smmu (0x\w+)", body), 0)
        acpi_sid, target = streams.get(name, (None, None))
        rec.update(linux=label, linux_sid=sid, iort_sid=acpi_sid,
                   dma_match=sid == acpi_sid and target == facts["smmu"]["apps_smmu"]["base"])
        if name.startswith("URS"):
            require('dr_mode = "host"' in dt_node(board, "&" + label) and
                    'status = "okay"' in dt_node(board, "&" + label[:-5]), "CRD host port")
    for name, label in (("I2C1", "i2c0"), ("UARD", "uart21")):
        body, rec = dt_node(soc, label), records[name]
        require(reg(body)[1::2] == [rec["base"], rec["length"]] and spi(body)[0] == rec["gsiv"], name)
    bus = dt_node(board, "&i2c0")
    for name, label in (("ECKB", "keyboard@3a"), ("TCPD", "touchpad@15")):
        body = dt_node(bus, label)
        records[name].update(linux_address=reg(body)[0],
                             linux_tlmm=int(match(r"interrupts-extended = <&tlmm (\d+)", body)))
    facts["panel"]["linux_compatible"] = match(r'compatible = "([^"]+)"',
                                               dt_node(dt_node(board, "&mdss_dp3"), "panel"))


def capture(root, linux, iasl):
    def table(sig):
        filename = "reg_1_DSDT" if sig == "DSDT" else sig
        return acpi((root / "acpi" / (filename + ".bin")).read_bytes(), sig)

    records = parse_asl(disassemble(table("DSDT"), iasl))
    memory = smbios((root / "smbios_raw.bin").read_bytes())
    memory["windows_visible_bytes"] = windows(root, records)
    timer = struct.unpack_from("<8I", table("GTDT"), 48)
    ports = dbg2(table("DBG2"))
    for name in ("UARD", *USB_NAMES[:3]):
        require(ports[r"\_SB." + name] == records[name]["base"], f"{name} DBG2")
    spcr = table("SPCR")
    require(u(spcr, 44, 8) == records["UARD"]["base"], "SPCR address")
    records["UARD"]["spcr_gsiv"] = u(spcr, 54)
    facts = {
        "linux_v6.18_sha256": LINUX,
        "memory": memory, "gic": madt(table("APIC")), "arm_boot_arch": u(table("FACP"), 129, 2),
        "timer": {"gsiv": list(timer[::2]), "flags": list(timer[1::2])},
        "panel": edid((root / "edid" / "edid_2_BOE0A92.bin").read_bytes()),
        "usb": {name: records[name] for name in USB_NAMES},
        "input": {name: records[name] for name in ("I2C1", "ECKB", "TCPD")},
        "debug_uart": records["UARD"],
    }
    crosscheck(linux, facts, *iort(table("IORT")), records)
    return facts


def validate(facts):
    """Public CI can check the stage-one contract without machine-private inputs."""
    mem = facts["memory"]
    require(mem["base"] == 0x80000000 and mem["end_exclusive"] - mem["base"] ==
            mem["installed_bytes"] == 16 << 30, "CRD RAM")
    require(0 < mem["windows_visible_bytes"] < mem["installed_bytes"], "visible RAM")
    require(facts["linux_v6.18_sha256"] == LINUX and facts["arm_boot_arch"] == 1, "reference")
    gic = facts["gic"]
    require(gic["mpidr"] == [(i // 4 << 16) | (i % 4 << 8) for i in range(12)] and
            gic["gicr"] == [0x17080000 + i * 0x40000 for i in range(12)] and
            gic["gicd"] == 0x17000000 and gic["its"] == 0x17040000, "GIC topology")
    require(facts["timer"]["gsiv"] == [29, 30, 27, 26], "timer")
    require(facts["smmu"]["apps_smmu"]["base"] == 0x15000000, "APPS SMMU")
    usb = facts["usb"]
    require(set(usb) == set(USB_NAMES), "USB count")
    for i, name in enumerate(USB_NAMES):
        rec = usb[name]
        require(rec["dma_match"] is (i < 3) and (rec["iort_sid"] == rec["linux_sid"]) == (i < 3),
                f"{name} SID")
        require((rec["base"], rec["gsiv"], rec["iort_sid"]) ==
                [(0xa600000, 387, 0x1420), (0xa800000, 389, 0x1460), (0xa000000, 385, 0x14a0),
                 (0xa400000, 339, 0x14e0), (0xa200000, 272, None)][i], f"{name} route")
    panel = facts["panel"]
    require(panel["id"] == "BOE0A92" and
            [(t["width"], t["height"], t["clock_khz"], t["refresh_hz"]) for t in panel["timings"]]
            == [(2560, 1600, 538560, 120), (2560, 1600, 403920, 90)], "BOE DTDs")
    require([facts["input"][k]["address"] for k in ("ECKB", "TCPD")] == [0x3a, 0x2c], "HID addresses")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--linux", type=Path, help="directory of the three pinned Linux source files")
    parser.add_argument("--iasl", default="iasl")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="regenerate the sanitized report")
    mode.add_argument("--check", action="store_true", help="validate and optionally reproduce the report")
    args = parser.parse_args()
    if bool(args.capture) != bool(args.linux) or (args.write and not args.capture):
        parser.error("--capture and --linux must be supplied together and are required for --write")
    if args.capture:
        facts = capture(args.capture, args.linux, args.iasl)
        validate(facts)
        output = (json.dumps(facts, indent=2, sort_keys=True) + "\n").encode()
        if args.write:
            REPORT.parent.mkdir(exist_ok=True)
            REPORT.write_bytes(output)
        else:
            require(output == REPORT.read_bytes(), "capture differs from tracked CRD facts")
        print("ACPI + EDID + SMBIOS + Windows + Linux v6.18 cross-check passed")
    else:
        validate(json.loads(REPORT.read_bytes()))
        print("CRD summary contract passed (no raw capture in this check)")


if __name__ == "__main__":
    main()
