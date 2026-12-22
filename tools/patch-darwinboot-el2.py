#!/usr/bin/env python3
"""Apply CRD UEFI diagnostics and native EL1 handoff to pinned UniXNU/DarwinBoot."""
import argparse
from pathlib import Path

DARWINBOOT_C_OLD = """  if ((Request->KextCount != 0) || (Request->DeviceTree != NULL) || (Request->DeviceTreeSize != 0) ||
      (DarwinCurrentEl () != 4)) {
    Print (L"DARWINBOOT: unsupported inputs or exception level; firmware retained\\n");"""

DARWINBOOT_C_NEW = """  if ((Request->KextCount != 0) || (Request->DeviceTree != NULL) || (Request->DeviceTreeSize != 0) ||
      ((DarwinCurrentEl () != 4) && (DarwinCurrentEl () != 8))) {
    Print (L"DARWINBOOT: unsupported inputs or exception level EL%u; firmware retained\\n",
           (UINT32)(DarwinCurrentEl () >> 2));"""

TRUST_FREE = '    FreePool (TrustCaches); TrustCaches = NULL;'
TRUST_READBACK = """    // Verify the final ADT pair and bytes while the source is still available.
    if ((U64 ((UINT8 *)(UINTN)(TreeAddress + TrustCacheOffset)) != TrustCacheAddress) ||
        (U64 ((UINT8 *)(UINTN)(TreeAddress + TrustCacheOffset + 8)) != TrustCacheSize) ||
        (CompareMem ((VOID *)(UINTN)TrustCacheAddress, TrustCaches, TrustCacheSize) != 0)) {
      Status = EFI_COMPROMISED_DATA;
      goto Fail;
    }
""" + TRUST_FREE

ENTRY_S_OLD = """  ic iallu
  dsb sy
  isb
  mrs x4, sctlr_el1
  bic x4, x4, #1
  bic x4, x4, #4
  bic x4, x4, #0x1000
  msr sctlr_el1, x4
  isb
  tlbi vmalle1
  dsb sy
  isb
  br x1"""

ENTRY_S_NEW = """  ic iallu
  dsb sy
  isb
  mrs x4, CurrentEL
  cmp x4, #8
  b.ne 5f
  mrs x4, sctlr_el2
  bic x4, x4, #1
  bic x4, x4, #4
  bic x4, x4, #0x1000
  msr sctlr_el2, x4
  isb
  tlbi alle2
  dsb sy
  isb
  mov x4, #(1 << 31)
  msr hcr_el2, x4
  msr hstr_el2, xzr
  mrs x4, cnthctl_el2
  orr x4, x4, #3
  msr cnthctl_el2, x4
  msr cntvoff_el2, xzr
  mov x4, #0x33ff
  msr cptr_el2, x4
  mrs x4, midr_el1
  msr vpidr_el2, x4
  mrs x4, mpidr_el1
  msr vmpidr_el2, x4
  mrs x4, id_aa64pfr0_el1
  ubfx x4, x4, #24, #4
  cbz x4, 6f
  mrs x4, s3_4_c12_c9_5
  orr x4, x4, #0xf
  msr s3_4_c12_c9_5, x4
  isb
6:
  mrs x4, sctlr_el1
  bic x4, x4, #1
  bic x4, x4, #4
  bic x4, x4, #0x1000
  bic x4, x4, #0x80000
  msr sctlr_el1, x4
  isb
  tlbi vmalle1
  dsb sy
  isb
  mov x4, sp
  msr sp_el1, x4
  msr elr_el2, x1
  mov x4, #0x3c5
  msr spsr_el2, x4
  eret
5:
  mrs x4, sctlr_el1
  bic x4, x4, #1
  bic x4, x4, #4
  bic x4, x4, #0x1000
  msr sctlr_el1, x4
  isb
  tlbi vmalle1
  dsb sy
  isb
  br x1"""


def replace_once(text, old, new):
    count = text.count(old)
    if count != 1:
        raise ValueError(f'Expected one match for {old!r} in pinned DarwinBoot, found {count}')
    return text.replace(old, new, 1)


START = r'''  if (!CrdCheckMedia (mImage, Request->Volume, &Media)) {
    Print (L"CRD: only the marked USB boot volume is allowed\n");
    return EFI_ACCESS_DENIED;
  }
  OutsideCount = 0;
  OutsideBytes = 0;
  Log = CrdOpenLog (Request->Volume);
  if (!Log) { Print (L"CRD: ESP log unavailable\n"); }
  Status = CrdPrepare (Log, &Media, CommandLine, sizeof (CommandLine));
  if (!EFI_ERROR (Status)) { Status = ReadBootVideo (Video, Log); }
  CrdFlushLog (Log);
  if (EFI_ERROR (Status)) { goto Fail; }
'''

GOP = r'''  if (EFI_ERROR (Status)) {
    CrdLog (Log, "GOP unavailable status=%r", Status);
    return Status;
  }
  if (Gop->Mode && Gop->Mode->Info && (Gop->Mode->SizeOfInfo >= sizeof (*Gop->Mode->Info))) {
    EFI_GRAPHICS_OUTPUT_MODE_INFORMATION *Info = Gop->Mode->Info;
    CrdLog (Log, "GOP mode=%u/%u width=%u height=%u pixels-per-line=%u format=%u masks=%x/%x/%x/%x base=0x%Lx bytes=0x%Lx",
            Gop->Mode->Mode, Gop->Mode->MaxMode, Info->HorizontalResolution,
            Info->VerticalResolution, Info->PixelsPerScanLine, (UINT32)Info->PixelFormat,
            Info->PixelInformation.RedMask, Info->PixelInformation.GreenMask,
            Info->PixelInformation.BlueMask, Info->PixelInformation.ReservedMask,
            Gop->Mode->FrameBufferBase, (UINT64)Gop->Mode->FrameBufferSize);
  }
  Status = DarwinBootVideoFromGop (Gop, Video);
  CrdLog (Log, "GOP validation=%r row-bytes=%Lu bpp=%Lu", Status, Video[2], Video[5]);
  return Status;'''

HANDOFF = r'''  CrdLog (Log, "handoff-attempt el=%u->1 va=0x%Lx pa=0x%Lx entry=0x%Lx window=0x%Lx head=0x%Lx usable=0x%Lx excluded=%Lu outside=0x%Lx ranges=%Lu trust-bytes=%Lu boot-args=%Lu",
          (UINT32)(DarwinCurrentEl () >> 2), Kernel.Base, Address,
          Address + Kernel.Entry - Kernel.Base, WindowSize, HeadSize, Args->MemorySizeActual,
          (UINT64)ExcludedCount, OutsideBytes, (UINT64)OutsideCount,
          (UINT64)TrustCacheSize, (UINT64)AsciiStrLen (CommandLine));
  for (Index = 0; Index < ExcludedCount; Index++) {
    CrdLog (Log, "window-exclusion pa=0x%Lx bytes=0x%Lx", DarwinRangeBase (Excluded, Index),
            DarwinRangeSize (Excluded, Index));
  }
  for (Index = 0; Index < OutsideCount; Index++) {
    CrdLog (Log, "outside pa=0x%Lx bytes=0x%Lx",
            DarwinRangeBase ((UINT8 *)(UINTN)(TreeAddress + OutsideOffset), Index),
            DarwinRangeSize ((UINT8 *)(UINTN)(TreeAddress + OutsideOffset), Index));
  }
  CrdFlushLog (Log);
  if (Log) { Log->Close (Log); Log = NULL; }
'''

# Only validated, fixed-size properties are modified. No offsets, lengths or paths move.
FREQ = '''    if (AsciiStrCmp ((CONST CHAR8 *)(Data + *Offset - 36), "timebase-frequency") == 0) {
      if (Length != 4) { return FALSE; }
      WriteUnaligned32 ((UINT32 *)(Data + *Offset), (UINT32)READ_SYSREG (cntfrq_el0));
    }
'''


def patch(root):
    path = root / 'DarwinBootPkg/Driver'
    c = (path / 'DarwinBoot.c').read_text()
    entry = (path / 'Entry.S').read_text()
    inf = (path / 'DarwinBoot.inf').read_text()
    video = (path / 'BootVideo.h').read_text()
    line = '  Status = gBS->HandleProtocol (Request->Volume, &gEfiSimpleFileSystemProtocolGuid, (VOID **)&Fs);'
    handoff = '  Print (L"DARWINBOOT: inputs validated; exiting boot services\\n");'
    trust = '    if (AsciiStrCmp ((CONST CHAR8 *)(Data + *Offset - 36), "TrustCache") == 0) {'
    for old, new in (
        (DARWINBOOT_C_OLD, DARWINBOOT_C_NEW),
        ('ReadBootVideo (UINT64 Video[6])',
         'ReadBootVideo (UINT64 Video[6], EFI_FILE_PROTOCOL *Log)'),
        ('STATIC\nEFI_STATUS\nReadBootVideo', '''STATIC VOID EFIAPI CrdLog (EFI_FILE_PROTOCOL *Log, CONST CHAR8 *Format, ...);

STATIC
EFI_STATUS
ReadBootVideo'''),
        ('''  if (Status == EFI_NOT_FOUND) { return EFI_SUCCESS; }
  if (EFI_ERROR (Status)) { return Status; }
  return DarwinBootVideoFromGop (Gop, Video);''', GOP),
        ('AdtNode (CONST UINT8 *Data,', 'AdtNode (UINT8 *Data,'),
        (trust, FREQ + trust),
        ('STATIC\nEFI_STATUS\nEFIAPI\nBoot (', '#include "CrdBoot.h"\n\nSTATIC\nEFI_STATUS\nEFIAPI\nBoot ('),
        ('  CHAR8                           CommandLine[1024];',
         '  CRD_MEDIA                       Media;\n  EFI_FILE_PROTOCOL               *Log;\n'
         '  CHAR8                           CommandLine[1024];'),
        (line, START + line),
        ('  Status = ReadBootVideo (Video);\n  if (EFI_ERROR (Status)) { goto Fail; }\n', ''),
        (line + '\n  if (EFI_ERROR (Status)) { return Status; }\n  Status = Fs->OpenVolume (Fs, &Root);\n'
         '  if (EFI_ERROR (Status)) { return Status; }',
         line + '\n  if (EFI_ERROR (Status)) { goto Fail; }\n  Status = Fs->OpenVolume (Fs, &Root);\n'
         '  if (EFI_ERROR (Status)) { goto Fail; }'),
        ('ReadFile (Root, TreePath, SIZE_128MB, &Policies, &PolicySize)',
         'ReadFile (Root, TreePath, 144 * SIZE_1MB, &Policies, &PolicySize)'),
        (TRUST_FREE, TRUST_READBACK),
        (handoff, HANDOFF + handoff),
        ('Fail:\n  if (Root != NULL)', '''Fail:
  CrdLog (Log, "boot refused status=%r", Status);
  CrdFlushLog (Log);
  if (Log) { Log->Close (Log); }
  if (Root != NULL)'''),
    ):
        c = replace_once(c, old, new)
    # Framebuffer output stays in the current UEFI format. The boot console uses
    # white/black text, so a red/blue swap on RGBX only changes colored markers.
    video = replace_once(video,
        '  if (Info->PixelFormat != PixelBlueGreenRedReserved8BitPerColor) { return EFI_UNSUPPORTED; }',
        '''  if ((Info->PixelFormat != PixelBlueGreenRedReserved8BitPerColor) &&
      (Info->PixelFormat != PixelRedGreenBlueReserved8BitPerColor) &&
      !((Info->PixelFormat == PixelBitMask) && (Info->PixelInformation.GreenMask == 0xff00) &&
        (((Info->PixelInformation.RedMask == 0xff0000) && (Info->PixelInformation.BlueMask == 0xff)) ||
         ((Info->PixelInformation.BlueMask == 0xff0000) && (Info->PixelInformation.RedMask == 0xff))))) {
    return EFI_UNSUPPORTED;
  }''')
    for old, new in (
        ('  DarwinBoot.c\n', '  DarwinBoot.c\n  CrdMedia.h\n  CrdBoot.h\n'),
        ('  MdePkg/MdePkg.dec\n', '  MdePkg/MdePkg.dec\n  MdeModulePkg/MdeModulePkg.dec\n'),
        ('  BaseLib\n', '  BaseLib\n  DevicePathLib\n'),
        ('[Protocols]\n', '''[Protocols]
  gEfiDevicePathProtocolGuid ## CONSUMES
  gEfiUsb2HcProtocolGuid ## SOMETIMES_CONSUMES
  gEfiPciIoProtocolGuid ## SOMETIMES_CONSUMES
  gEdkiiNonDiscoverableDeviceProtocolGuid ## SOMETIMES_CONSUMES
  gEfiI2cMasterProtocolGuid ## SOMETIMES_CONSUMES
  gEdkiiIoMmuProtocolGuid ## SOMETIMES_CONSUMES
'''),
        ('[Guids]\n', '[Guids]\n  gEdkiiNonDiscoverableXhciDeviceGuid ## SOMETIMES_CONSUMES\n'),
    ):
        inf = replace_once(inf, old, new)
    entry = replace_once(entry, ENTRY_S_OLD, ENTRY_S_NEW)
    entry = replace_once(entry, 'EL1 only.', 'Enter EL1 directly or via EL2 ERET.')
    for name in ['CrdMedia.h', 'CrdBoot.h']:
        (path / name).write_bytes((Path(__file__).parent / 'crd-uefi' / name).read_bytes())
    for name, text in [('DarwinBoot.c', c), ('Entry.S', entry), ('DarwinBoot.inf', inf), ('BootVideo.h', video)]:
        (path / name).write_bytes(text.encode('utf-8'))
    print(f'Patched DarwinBoot in {path} for CRD GOP and native EL1 handoff')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--driver-dir', required=True, type=Path)
    patch(parser.parse_args().driver_dir)
