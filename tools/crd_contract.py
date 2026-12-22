"""Shared checks on the resolved platform, final ADT, boot line and media binding."""
import json
from pathlib import Path
import struct

HERE = Path(__file__).resolve().parent
LOG_BLOCKS = 1027
BLOCK = 4096
MAX_ARGS = 1023
# DarwinBoot appends the measured timer frequency and authenticated route.
ROUTE_SPACE = 80


def require(condition, message):
    if not condition:
        raise ValueError(message)


def parse_adt(blob):
    nodes = {}

    def visit(pos, parent, depth):
        require(depth < 24 and pos + 8 <= len(blob), "truncated ADT or excess nesting")
        props, children = struct.unpack_from("<II", blob, pos)
        pos += 8
        attrs = {}
        for _ in range(props):
            key, length = struct.unpack_from("<32sI", blob, pos)
            key = key.rstrip(b"\0").decode("ascii")
            pos += 36
            length &= 0xffffff
            require(key and key not in attrs and length <= len(blob) - pos, "duplicate/truncated ADT property")
            attrs[key] = blob[pos:pos+length]
            pos += (length + 3) & ~3
        name = attrs["name"].rstrip(b"\0").decode("ascii")
        path = parent + "/" + name
        require(name and "/" not in name and path not in nodes, "invalid ADT path")
        nodes[path] = attrs
        for _ in range(children):
            pos = visit(pos, path, depth + 1)
        return pos

    require(visit(0, "", 0) == len(blob), "extra ADT bytes")
    return nodes


def check_adt(blob, facts=None):
    if facts is None:
        facts = json.loads((HERE.parent / "hardware/crd.json").read_bytes())
    mem, gic = facts["memory"], facts["gic"]
    tree = parse_adt(blob)
    root = "/device-tree"
    chosen = tree[root + "/chosen"]
    info = tree[root + "/chosen/crd-info"]
    maps = tree[root + "/chosen/memory-map"]
    u32 = lambda x: struct.pack("<I", x)
    u64 = lambda x: struct.pack("<Q", x)
    require(b"qcom,x1e80100-crd" in tree[root]["compatible"].split(b"\0"), "wrong board")
    require(chosen["dram-base"] == u64(mem["base"]) and chosen["dram-size"] == u64(16 << 30)
            and mem["installed_bytes"] == 16 << 30 and mem["base"] + (16 << 30) == mem["end_exclusive"],
            "SMBIOS envelope mismatch")
    require(chosen["darwinboot-memory-size"] == u64(6 << 30), "bootstrap window")
    for name in ("excluded", "outside"):
        require(chosen["darwinboot-memory-" + name] == bytes(64 * 16), "EFI handoff slots")
    require(chosen["darwinboot-loader-inputs"] == bytes(64), "EFI input slots")
    require(set(maps) == {"name", "RootPolicies", "PackedRAMDisk", "TrustCache"}
            and all(v == bytes(16) for k, v in maps.items() if k != "name"), "invalid loader mappings")
    require(tree[root + "/psci"]["method"] == b"smc\0" and facts["arm_boot_arch"] == 1, "PSCI method")
    require(len([p for p in tree if p.startswith(root + "/cpus/")]) == len(gic["mpidr"]) == 12, "GICC count")
    for i, affinity in enumerate(gic["mpidr"]):
        cpu = tree[root + "/cpus/cpu" + str(i)]
        require(cpu["reg"] == u32(affinity) and cpu["timebase-frequency"] == u32(19200000), "CPU metadata")
    arm = root + "/arm-io"
    require([k for k in tree if k.startswith(arm + "/")] == [arm + "/intc"], "unexpected MMIO device")
    _, base, size = struct.unpack("<QQQ", tree[arm]["ranges"])
    intc = tree[arm + "/intc"]
    dist, nd, redist, nr = struct.unpack("<QQQQ", intc["reg"])
    require((dist + base, nd, redist + base, nr) == (gic["gicd"], 0x10000, gic["gicr"][0], 0x300000)
            and redist + nr <= size and gic["gicr"] == list(range(base + redist, base + redist + nr, 0x40000))
            and intc["AAPL,phandle"] == intc["interrupt-parent"], "GIC layout or provider")
    require(info["panel"] == facts["panel"]["id"].encode() + b"\0" and info["display-path"] == b"firmware-gop\0"
            and info["installed-mib"] == u32(16384) and info["i2c1-base"] == u32(facts["input"]["I2C1"]["base"])
            and info["apps-smmu-base"] == u32(facts["smmu"]["apps_smmu"]["base"]), "inventory")
    for name, route in facts["usb"].items():
        require((info.get(name.lower() + "-base") == u32(route["base"])) == route["dma_match"], "USB inventory")
    require(not any("gpu" in p.lower() for p in tree), "unexpected GPU node")
    return tree


def checked_args(line, bound=False):
    keys = [x.split("=", 1)[0] for x in line.split()]
    require(len(keys) == len(set(keys)) and line == " ".join(line.split()) and line.isascii()
            and line.isprintable(), "invalid/duplicate boot arguments")
    require({"-v", "vc-text=1", "window-auto=0", "native-source-storage=1", "crd-usb-root=1"} <= set(line.split()),
            "missing stage 1 arguments")
    require(not any(k.startswith(("gpu", "fb-", "crd-port", "crd-xhci", "timebase-", "yoga", "offline-"))
                    for k in keys), "unexpected display or firmware override")
    extra = "" if bound else (" crd-usb-root-lba=4294967295 crd-usb-root-sectors=4294967295"
                              " crd-usb-log-lba=4294967295 crd-usb-log-id=" + "f" * 32)
    require(len((line + extra).encode()) + ROUTE_SPACE <= MAX_ARGS, "boot-args overflow")
    return line


def media_binding(base_args, sectors, root_lba, root_count, log_lba, identity):
    """Pure calculation only. All LBAs count 512-byte sectors on the entire USB device."""
    require(len(identity) == 16 and any(identity), "empty log identity")
    require(0 < sectors <= 0xffffffff and root_lba >= 2048 and log_lba >= 2048 and root_count > 0
            and (root_lba | root_count | log_lba) % 8 == 0, "sector range/alignment")
    root_end, log_end = root_lba + root_count, log_lba + LOG_BLOCKS * 8
    require(max(root_end, log_end) <= sectors and (root_end <= log_lba or log_end <= root_lba),
            "overlapping or out-of-disk root/log")
    line = checked_args(f"{base_args} crd-usb-root-lba={root_lba} crd-usb-root-sectors={root_count}"
                        f" crd-usb-log-lba={log_lba} crd-usb-log-id={identity.hex()}", bound=True)
    header = struct.pack("<8s16s5I", b"CRDLOG01", identity, LOG_BLOCKS, sectors, root_lba, root_count, log_lba)
    return line, header.ljust(LOG_BLOCKS * BLOCK, b"\0")
