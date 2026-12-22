#!/usr/bin/env python3
"""Exercise the pinned framework's actual DTB -> ADT path before a long kernel build."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from crd_contract import require, check_adt, checked_args, media_binding, ROUTE_SPACE

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("status", type=Path)
parser.add_argument("--framework", type=Path, required=True)
parser.add_argument("--adt", type=Path)
args = parser.parse_args()
resolved = json.loads(args.status.read_bytes())
board = resolved["board"]
config = dict(x.split("=", 1) for x in Path(resolved["config_path"]).read_text().splitlines()
              if x.startswith("CONFIG_") and "=" in x)
for option, val in {"ARMCPU": "y", "ARM_DT_PLATFORM": "y", "SOURCE_STORAGE": "y", "NATIVE_RAM_BLOCK": "y",
                    "NATIVE_ADRENO": "n", "NATIVE_LEGACY_DISPLAY": "n", "BOOT_PROGRESS": "n"}.items():
    require(config["CONFIG_XNU_" + option] == val, option)
require({c["id"] for c in resolved["components"]} ==
        {"ArmDTPlatform", "ArmCpu", "RamBlock", "XnuPrelink", "DarwinBoot", "ShengUfs", "VerifiedRoot",
         "VirtioMmioBlock"}, "unexpected component set")
require(not board["payload"]["runtime"]["gpu_addon"], "GPU addon")
sys.path.insert(0, str(args.framework.resolve() / "scripts"))
from unixnu import devicetree

with tempfile.TemporaryDirectory() as work:
    dtb = Path(work) / "crd.dtb"
    subprocess.run(["dtc", "-I", "dts", "-O", "dtb", "-o", dtb, root / "dts/acer_crd.dts"], check=True)
    blob = devicetree.generate(dtb, board, unique_chip_id="1", root_policies=True, data=True, trust=True)
    check_adt(blob)
    if args.adt:
        args.adt.write_bytes(blob)
    line = checked_args(" ".join(board["payload"]["kernel_args"]) + " native-source-storage=1 crd-usb-root=1")
    example, _ = media_binding(line, 100000000, 2097152, 40000000, 50000000, bytes(range(16)))
    print(f"Validated {len(blob)} ADT bytes. Args: base {len(line)}, example {len(example)}, route reserve {ROUTE_SPACE}.")
    # Negative test: a wrong memory envelope must not reach a packaged system.
    import struct
    bad = bytearray(blob)
    pos = bad.index(b"dram-size\0") + 36
    struct.pack_into("<Q", bad, pos, 32 << 30)
    try:
        check_adt(bad)
    except ValueError:
        pass
    else:
        raise ValueError("accepted the wrong RAM capacity")
