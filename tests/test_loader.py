"""Run the loader's C path and argument logic on synthetic EFI paths. No disk access."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
MEDIA = (TOOLS / "crd-uefi/CrdMedia.h").read_text(encoding="utf-8")
BOOT = (TOOLS / "crd-uefi/CrdBoot.h").read_text(encoding="utf-8")

SHIM = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>

#define STATIC static
#define BOOLEAN int
#define UINT32 uint32_t
#define UINT64 unsigned long long
#define UINTN size_t
#define CHAR8 char
#define FALSE 0
#define TRUE 1
#define MAX_UINT32 UINT32_MAX
#define EFI_STATUS int
#define EFI_INVALID_PARAMETER 1
#define EFI_BAD_BUFFER_SIZE 2
#define AsciiStrStr strstr
#define AsciiStrLen strlen
#define ZeroMem(x,n) memset(x,0,n)
#define EfiMemoryMappedIO 11
#define HARDWARE_DEVICE_PATH 1
#define ACPI_DEVICE_PATH 2
#define MESSAGING_DEVICE_PATH 3
#define MEDIA_DEVICE_PATH 4
#define MSG_USB_DP 5
#define MSG_DEVICE_LOGICAL_UNIT_DP 17
#define MEDIA_HARDDRIVE_DP 1
#define HW_MEMMAP_DP 3

#pragma pack(push,1)
typedef struct { uint8_t type, sub; uint16_t len; } EFI_DEVICE_PATH_PROTOCOL;
typedef struct { EFI_DEVICE_PATH_PROTOCOL h; uint8_t ParentPortNumber, Interface; } USB_DEVICE_PATH;
typedef struct { EFI_DEVICE_PATH_PROTOCOL h; uint8_t Lun; } DEVICE_LOGICAL_UNIT_DEVICE_PATH;
typedef struct { EFI_DEVICE_PATH_PROTOCOL h; uint8_t fields[38]; } HARDDRIVE_DEVICE_PATH;
typedef struct {
    EFI_DEVICE_PATH_PROTOCOL h; UINT32 MemoryType; UINT64 StartingAddress, EndingAddress;
} MEMMAP_DEVICE_PATH;
#pragma pack(pop)
#define IsDevicePathValid(p,size) ((p) != NULL)
#define IsDevicePathMultiInstance(p) 0
#define IsDevicePathEnd(n) ((n)->type == 127)
#define NextDevicePathNode(n) ((EFI_DEVICE_PATH_PROTOCOL *)((char *)(n) + (n)->len))
#define DevicePathType(n) ((n)->type)
#define DevicePathSubType(n) ((n)->sub)
#define DevicePathNodeLength(n) ((n)->len)

static UINTN AsciiSPrint(char *out, size_t size, const char *fmt, UINT64 value, ...) {
    if (!strcmp(fmt, " timebase-hz=%Lu")) return snprintf(out, size, " timebase-hz=%llu", value);
    assert(!strcmp(fmt, " crd-xhci=0x%Lx crd-port=%u"));
    va_list args;
    va_start(args, value);
    UINT32 port = va_arg(args, UINT32);
    va_end(args);
    return snprintf(out, size, " crd-xhci=0x%llx crd-port=%u", value, port);
}
static int AsciiStrCatS(char *out, size_t size, const char *suffix) {
    assert(strlen(out)+strlen(suffix) < size);
    strcat(out,suffix);
    return 0;
}
"""

CASES = r"""
int main(void) {
    CRD_MEDIA m;
    struct {
        MEMMAP_DEVICE_PATH mm;
        USB_DEVICE_PATH upstream, downstream;
        HARDDRIVE_DEVICE_PATH partition;
        EFI_DEVICE_PATH_PROTOCOL end;
    } p = {
        {{1,3,24},11,0xa600000,0xa60ffff},
        {{3,5,6},0,0}, {{3,5,6},1,0}, {{4,1,42},{0}}, {127,255,4}
    };
    assert(CrdParsePath(&p.mm.h, &m));
    assert(m.Hops == 2 && m.Port == 2 && m.MemoryBase == 0xa600000);
    assert(CrdParsePath(&p.downstream.h, &m));
    assert(m.Hops == 1 && m.Port == 2 && m.MemoryBase == 0);
    assert(!CrdParsePath(&p.partition.h, &m));
    p.downstream.h.sub = 23; // NVMe namespace
    assert(!CrdParsePath(&p.downstream.h, &m));
    assert(!CrdParsePath(&p.mm.h, &m));
    p.downstream.h.sub = MSG_USB_DP;
    p.downstream.h.len--;
    assert(!CrdParsePath(&p.downstream.h, &m));

    assert(!CrdSelectBase(0,0,0));
    assert(!CrdSelectBase(0xa600000,0xa000000,0));
    assert(!CrdSelectBase(0,0xa600000,0xa800000));
    assert(!CrdSelectBase(0,0,0xa200000));
    assert(!CrdSelectBase(0xa400000,0,0));
    assert(CrdSelectBase(0xa000000,0,0xa000000)==0xa000000);
    assert(CrdSelectBase(0,0xa600000,0)==0xa600000);
    assert(CrdSelectBase(0,0,0xa800000)==0xa800000);

    char cmd[1024] = "-v";
    assert(!CrdAppendArgs(cmd,sizeof(cmd),19200000,0,0));
    assert(!strcmp(cmd,"-v timebase-hz=19200000"));
    assert(CrdAppendArgs(cmd,sizeof(cmd),24000000,0,0) == EFI_INVALID_PARAMETER);
    strcpy(cmd,"crd-xhci=0xa600000");
    assert(CrdAppendArgs(cmd,sizeof(cmd),24000000,0,0) == EFI_INVALID_PARAMETER);
    strcpy(cmd,"crd-port=1");
    assert(CrdAppendArgs(cmd,sizeof(cmd),24000000,0,0) == EFI_INVALID_PARAMETER);
    strcpy(cmd,"");
    assert(CrdAppendArgs(cmd,sizeof(cmd),0,0,0) == EFI_INVALID_PARAMETER);
    const char *suffix = " timebase-hz=24000000 crd-xhci=0xa800000 crd-port=2";
    size_t fit = sizeof(cmd)-strlen(suffix)-1;
    memset(cmd,'v',fit+1);
    cmd[fit+1] = 0;
    assert(CrdAppendArgs(cmd,sizeof(cmd),24000000,0xa800000,2) == EFI_BAD_BUFFER_SIZE);
    assert(strlen(cmd) == fit+1);
    cmd[fit] = 0;
    assert(!CrdAppendArgs(cmd,sizeof(cmd),24000000,0xa800000,2));
    assert(strlen(cmd) == 1023 && !strcmp(cmd+fit,suffix));
    return 0;
}
"""


class LoaderTests(unittest.TestCase):
    def test_synthetic_paths_and_args(self):
        source = "\n".join([
            "#include <stdarg.h>", SHIM,
            MEDIA[MEDIA.index("typedef struct"):MEDIA.index("STATIC\nBOOLEAN\nCrdTagPresent")],
            BOOT[BOOT.index("STATIC\nUINT64\nCrdSelectBase"):BOOT.index("STATIC\nUINT64\nCrdUsbBase")],
            BOOT[BOOT.index("STATIC\nEFI_STATUS\nCrdAppendArgs"):BOOT.index("STATIC\nEFI_STATUS\nCrdPrepare")],
            CASES,
        ])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "loader.c"
            exe = path.with_suffix(".exe" if os.name == "nt" else ".out")
            path.write_bytes(source.encode("utf-8"))
            subprocess.run([shutil.which("clang") or "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                            str(path), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_media_check_precedes_log_open(self):
        import runpy
        start = runpy.run_path(str(TOOLS / "patch-darwinboot-el2.py"))["START"]
        self.assertLess(start.index("CrdCheckMedia"), start.index("CrdOpenLog"))
        self.assertIn('CompareMem (Tag, "CRDESP01", 8)', MEDIA)
        self.assertIn("Media->Hops != 1", BOOT)
        self.assertIn("Node != Media->UsbNode", BOOT)
        self.assertNotIn("SetMode (", BOOT)


if __name__ == "__main__":
    unittest.main()
