#!/usr/bin/env python3
"""Restrict the first-stage UniXNU application to its own marked USB boot volume."""
import argparse
from pathlib import Path


def splice(text, start, end, replacement):
    if text.count(start) != 1:
        raise ValueError(f'unexpected UniXNU revision at {start!r}')
    left = text.index(start)
    right = text.index(end, left + len(start))
    return text[:left] + replacement + text[right:]


def patch(tree):
    lib = tree / 'package/UniXNUPkg/Library/UniXNULib'
    main = (lib / 'Main.c').read_text()
    cfg = (lib / 'Config.c').read_text()
    boot = (lib / 'Boot.c').read_text()
    main = splice(main, '  //\n  // Storage may not be connected', '  UniXNUConfigLoad (', '''  // External USB only. Do not bind drivers to unrelated controllers.
  CRD_MEDIA Media;
  if (!CrdCheckMedia (ImageHandle, NULL, &Media)) {
    Print (L"CRD: boot requires a marked USB ESP\\n");
    return EFI_ACCESS_DENIED;
  }

''')
    main = main.replace('#include "Internal.h"', '#include "Internal.h"\n#include "CrdMedia.h"')
    main = splice(main, '  UniXNUPublishSlices (&Config);', '  //\n  // Drivers before', '''  // The CRD bundle has no block slices or additional storage drivers.
  if (Config.SliceCount || Config.AcpiCount || (Config.DriverCount > 1)) { return EFI_ACCESS_DENIED; }
  Config.ConnectAll = FALSE;

''')
    cfg = splice(cfg, '//\n// Add an entry for the removable-media loader', '// ---', '')
    cfg = splice(cfg, '  EFI_HANDLE                 *Handles;', '  BOOLEAN                    Loaded;', '')
    cfg = splice(cfg, '  // The volume UniXNU was started from wins;', '  if (!EFI_ERROR (gBS->HandleProtocol',
                 '  // Use only the device that loaded this image.\n')
    cfg = splice(cfg, '  if (!Loaded && (Config->Error', '  if (Loaded) {', '')
    cfg = splice(cfg, '    if (AddFallbackLoaders (Config, ImageHandle)', '    Config->DefaultIndex = 0;',
                 '    AsciiStrCpyS (Config->Notice, sizeof (Config->Notice), "CRD: no boot entry on this ESP");\n')
    cfg = splice(cfg, '// Used when no configuration file', 'STATIC CONST CHAR8  mBuiltinConfig',
                 '// Fall back to firmware actions only. Do not inspect other disks.\n')
    boot = splice(boot, '  UniXNUSetEntryVariables (Entry);', '  if (EFI_ERROR (EfiGetSystemConfigurationTable',
                  '''  if (Entry->VariableCount || (Entry->Volume != Config->Volume)) { return EFI_ACCESS_DENIED; }

''')
    if ('LocateHandleBuffer' in cfg or 'UniXNUConnectAll (' in main or
            'UniXNUSetEntryVariables (' in boot or '#include "CrdMedia.h"' not in main):
        raise ValueError('unexpected fallback path in UniXNU')
    (lib / 'CrdMedia.h').write_bytes((Path(__file__).parent / 'crd-uefi/CrdMedia.h').read_bytes())
    for name, text in [('Main.c', main), ('Config.c', cfg), ('Boot.c', boot)]:
        (lib / name).write_bytes(text.encode('utf-8'))
    print('Restricted UniXNU to its own marked USB ESP')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tree', type=Path, required=True)
    patch(parser.parse_args().tree)
