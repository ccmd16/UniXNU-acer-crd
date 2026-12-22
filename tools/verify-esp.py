#!/usr/bin/env python3
"""Verify a downloaded CRD bundle and optionally add the Windows helper. No disk APIs."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tomllib
import zipfile

from crd_contract import check_adt, checked_args, require

ROOT = Path(__file__).resolve().parents[1]
EFI = "esp/EFI/"
PREFIX = EFI + "UniXNU/"
PAYLOAD = PREFIX + "Payloads/"
KERNEL = PAYLOAD + "kernel.macho"
APP = EFI + "BOOT/BOOTAA64.EFI"
DRIVER = PAYLOAD + "DarwinBoot.efi"
ESSENTIAL = {APP, DRIVER, KERNEL, KERNEL + ".adt", KERNEL + ".crypto-hmac.json", KERNEL + ".trustcache", KERNEL + ".vroot",
             PAYLOAD + "scratch-data.img", PREFIX + "unixnu.toml", PREFIX + "acer-crd.tag"}
SIDECARS = {"profile.toml", "START-HERE.md", "crd_contract.py", "build-usb-root.py", "read-crd-boot-log.py"}
HELPER = "Prepare-CrdUsb.ps1"
READER = "Read-CrdLog.ps1"


def verify_pe(blob, subsystem):
    require(blob[:2] == b"MZ", "DOS signature")
    start = struct.unpack_from("<I", blob, 0x3c)[0]
    require(blob[start:start+4] == b"PE\0\0", "PE signature")
    machine, count = struct.unpack_from("<HH", blob, start + 4)
    require(machine == 0xaa64 and count > 0, "expected AArch64")
    optional = start + 24
    require(struct.unpack_from("<H", blob, optional)[0] == 0x20b
            and struct.unpack_from("<H", blob, optional + 68)[0] == subsystem, "UEFI subsystem")
    require("acer-crd.tag".encode("utf-16le") in blob, "missing USB marker guard")
    if subsystem == 11:
        for key in (b"crd-boot-v1", b"handoff-attempt", b"crd-xhci", b"USB host path", b"GOP mode"):
            require(key in blob, "missing DarwinBoot diagnostic: " + repr(key))


def verify(path, source):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        want = ESSENTIAL | SIDECARS
        require(len(set(names)) == len(names) and set(names) in (want | {"manifest.json"},
                want | {"manifest.json", HELPER, READER}), "wrong or duplicate ZIP entries")
        m = json.loads(z.read("manifest.json"))
        require(m["source_commit"] == source and re.fullmatch("[0-9a-f]{40}", source), "build revision")
        require(set(m["sha256"]) == set(m["files"]) == set(names) - {"manifest.json"}, "file inventory")
        for name in sorted(m["sha256"]):
            require(z.getinfo(name).file_size == m["files"][name], "size: " + name)
            with z.open(name) as f:
                require(hashlib.file_digest(f, "sha256").hexdigest() == m["sha256"][name], "hash: " + name)
            if name.endswith((".py", ".ps1", ".toml")):
                require(b"\r" not in z.read(name), "line endings: " + name)
        require(z.read(PREFIX + "acer-crd.tag") == b"CRDESP01", "ESP marker")
        verify_pe(z.read(APP), 10)
        verify_pe(z.read(DRIVER), 11)
        menu = tomllib.loads(z.read(PREFIX + "unixnu.toml").decode())
        require(menu["boot"]["connect_all"] is False and menu["kits"]["autoload"] is False
                and menu["driver"] == [{"path": "Payloads/DarwinBoot.efi"}], "unsafe driver loading")
        xnu, reset = menu["entry"]
        require(xnu["id"] == menu["boot"]["default"] and xnu["path"] == "Payloads/kernel.macho"
                and xnu["initrd"] == "Payloads/scratch-data.img" and reset["action"] == "reset", "menu")
        require(checked_args(xnu["args"]) == m["boot_args"] and len(xnu["args"]) == m["boot_args_bytes"],
                "argument mismatch")
        tree = check_adt(z.read(KERNEL + ".adt"))
        seal = json.loads(z.read(KERNEL + ".crypto-hmac.json"))
        require(seal["kernel_sha256"] == m["sha256"][KERNEL], "kernel/report mismatch")
        with z.open(KERNEL) as f:
            magic, cpu, _, kind = struct.unpack("<IIII", f.read(16))
            require((magic, cpu, kind) == (0xfeedfacf, 0x100000c, 12), "arm64 fileset")
        with z.open(KERNEL + ".vroot") as f:
            require(struct.unpack("<8sQQQ", f.read(32)) == (b"VROOTB01", 1, 3, m["files"][KERNEL + ".vroot"]),
                    "three-volume policy")
        with z.open(PAYLOAD + "scratch-data.img") as f:
            require(f.read(8) == b"DBRDISK1", "Data seed")
        require(m["sha256"][KERNEL + ".trustcache"] ==
                "002db2e6ee9000c891bad43247bfa9c55ad6d3b2ee62e6c0b9e1965e78926da6", "trust inputs")
        print(f"PASS {path.name}: {len(names)} entries, arm64 app/driver/fileset, {len(tree)} ADT nodes, "
              f"{len(xnu['args'])} bytes of base args, SHA-256 and CRC checks complete.")
        return m


def package_owner(src, dest, source, m):
    require(HELPER not in m["files"], "already includes helper")
    additions = {HELPER: (ROOT / "tools" / HELPER).read_bytes(),
                 READER: (ROOT / "tools" / READER).read_bytes(),
                 "START-HERE.md": (ROOT / "docs/owner.md").read_bytes()}
    m["packaging_commit"] = subprocess.check_output(["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip()
    for name, raw in additions.items():
        require(b"\r" not in raw and raw, "unexpected helper or guide format")
        m["files"][name] = len(raw)
        m["sha256"][name] = hashlib.sha256(raw).hexdigest()
    with zipfile.ZipFile(src) as original, zipfile.ZipFile(dest, "x", zipfile.ZIP_DEFLATED, compresslevel=3) as out:
        out.writestr("manifest.json", json.dumps(m, indent=2) + "\n")
        for name in sorted(m["files"]):
            if name in additions:
                out.writestr(name, additions[name])
            else:
                with original.open(name) as f, out.open(name, "w") as g:
                    shutil.copyfileobj(f, g, 4 << 20)
    verify(dest, source)
    with dest.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    dest.with_suffix(".zip.sha256").write_bytes(f"{digest}  {dest.name}\n".encode())
    print(digest, dest.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--source", required=True, help="full kernel build commit")
    parser.add_argument("--owner", type=Path, help="new ZIP with reviewed owner guide and Windows helper")
    args = parser.parse_args()
    manifest = verify(args.archive, args.source)
    if args.owner:
        package_owner(args.archive, args.owner, args.source, manifest)
