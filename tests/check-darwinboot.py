#!/usr/bin/env python3
"""Host regression for a patched DarwinBoot tree. Requires clang and Python 3.11+."""
import argparse
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile

cli = argparse.ArgumentParser(description=__doc__)
cli.add_argument("darwinboot", type=Path)
cli.add_argument("adt", type=Path)
args = cli.parse_args()
driver = args.darwinboot.resolve() / "DarwinBootPkg/Driver"
env = os.environ.copy()
if sys.platform.startswith("linux"):
    env["LD_PRELOAD"] = subprocess.check_output(["gcc", "-print-file-name=libubsan.so"], text=True).strip()

for case in ["memory-window", "memory-outside", "loader-inputs", "kernel-parser", "packed-ramdisk", "adt-window"]:
    path = args.darwinboot.resolve() / f"Test/test-{case}.py"
    test = path.read_text()
    # memcpy shims should take unaligned byte addresses. Typed pointers would
    # introduce a fictitious alignment requirement in the host UBSan test.
    test = re.sub(r"(Unaligned\d+\((?:const )?)UINT\d+ \*p", r"\1void *p", test)
    if case == "adt-window":
        test = test.replace("int parse(const UINT8 *tree", "int parse(UINT8 *tree")
        test = test.replace("entry = '''", """preamble += '''
#define READ_SYSREG(x) 24000000
static void WriteUnaligned32(void *p, UINT32 value) { memcpy(p,&value,4); }
'''
entry = '''""")
        test += '''
    original = Path(ADT).read_bytes()
    tree = bytearray(original)
    name = b"timebase-frequency" + bytes(14) + struct.pack("<I", 4)
    assert tree.count(name + struct.pack("<I",19200000)) == 12
    ok, win, ex, cap, inputs = parse_all((ctypes.c_char*len(tree)).from_buffer(tree))
    assert ok and win == 6 << 30 and cap == 64 and 0 < inputs < len(tree)
    assert tree == original.replace(name + struct.pack("<I",19200000), name + struct.pack("<I",24000000))
    print("PASS: actual CRD ADT and 12 runtime clock replacements")
'''
    subprocess.run([sys.executable, "-c", f"__file__={str(path)!r}\nADT={str(args.adt.resolve())!r}\n" + test],
                   check=True, env=env, cwd=path.parent)

# Compile the real validator with minimal EFI data types. No firmware calls.
video = (driver / "BootVideo.h").read_text()
impl = video[video.index("STATIC\nEFI_STATUS\nDarwinBootVideoFromGop"):video.rindex("#endif")]
shim = r"""
#include <stdint.h>
#include <string.h>
#include <assert.h>
#define STATIC static
#define CONST const
#define EFI_STATUS int
#define EFI_SUCCESS 0
#define EFI_UNSUPPORTED 1
#define EFI_COMPROMISED_DATA 2
#define UINT64 uint64_t
#define MAX_UINT64 UINT64_MAX
#define ZeroMem(p,n) memset(p,0,n)
enum { PixelRedGreenBlueReserved8BitPerColor, PixelBlueGreenRedReserved8BitPerColor, PixelBitMask, PixelBltOnly };
typedef struct { uint32_t RedMask, GreenMask, BlueMask, ReservedMask; } Masks;
typedef struct {
    uint32_t HorizontalResolution, VerticalResolution, PixelFormat;
    Masks PixelInformation;
    uint32_t PixelsPerScanLine;
} EFI_GRAPHICS_OUTPUT_MODE_INFORMATION;
typedef struct {
    EFI_GRAPHICS_OUTPUT_MODE_INFORMATION *Info;
    uint64_t SizeOfInfo, FrameBufferBase, FrameBufferSize;
} Mode;
typedef struct { Mode *Mode; } EFI_GRAPHICS_OUTPUT_PROTOCOL;
"""
cases = r"""
int main(void) {
    UINT64 v[6];
    EFI_GRAPHICS_OUTPUT_MODE_INFORMATION i = {2560, 1600, 0, {0xff0000,0xff00,0xff,0}, 2688};
    Mode m = {&i, sizeof(i), 0x93000000, 2688*1600*4};
    EFI_GRAPHICS_OUTPUT_PROTOCOL g = {&m};
    for (unsigned fmt = 0; fmt <= 2; fmt++) {
        i.PixelFormat = fmt;
        assert(!DarwinBootVideoFromGop(&g,v));
        assert(v[0] == m.FrameBufferBase && v[2] == 10752 && v[3] == 2560 && v[4] == 1600 && v[5] == 32);
    }
    i.PixelInformation.RedMask = 0x3ff00000;
    assert(DarwinBootVideoFromGop(&g,v) == EFI_UNSUPPORTED);
    i.PixelFormat = PixelBltOnly;
    assert(DarwinBootVideoFromGop(&g,v) == EFI_UNSUPPORTED);
    i.PixelFormat = 1;
    m.FrameBufferSize--;
    assert(DarwinBootVideoFromGop(&g,v) == EFI_COMPROMISED_DATA);
    m.FrameBufferSize++;
    i.PixelsPerScanLine = 2559;
    assert(DarwinBootVideoFromGop(&g,v) == EFI_COMPROMISED_DATA);
    i.PixelsPerScanLine = 2688;
    m.FrameBufferBase = UINT64_MAX - 3;
    assert(DarwinBootVideoFromGop(&g,v) == EFI_COMPROMISED_DATA);
    m.FrameBufferBase = 0;
    assert(DarwinBootVideoFromGop(&g,v) == EFI_COMPROMISED_DATA);
    return 0;
}
"""
with tempfile.TemporaryDirectory() as temp:
    out = Path(temp) / "gop"
    subprocess.run(["clang", "-std=c11", "-Wall", "-Wextra", "-Werror", "-x", "c", "-", "-o", out],
                   input=shim + impl + cases, text=True, check=True)
    subprocess.run([out], check=True)
print("PASS: GOP padded stride, RGBX/BGRX/masks, invalid formats and aperture bounds")
