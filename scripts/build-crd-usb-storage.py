#!/usr/bin/env python3
"""Build the upstream verified storage runtime with the Crd USB transport."""
import os
from pathlib import Path
import re
import shutil
import sys


TREE = Path(__file__).resolve().parents[1]
DEVICE = Path(os.environ['UNIXNU_DEVICE'])
REFERENCE = Path(os.environ['CRD_STORAGE_REFERENCE'])
OUTPUT = TREE / 'build/crd-usb-sources'
POLICY_LIMIT = 144 * 1024 * 1024


def replace(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f'Expected one upstream source anchor {old!r}')
    return source.replace(old, new, 1)


def body(source, signature, implementation):
    # These definitions start and end at column zero in the pinned component.
    pattern = rf'(?m)^({re.escape(signature)}[^\n]*\n)\{{\n.*?^\}}$'
    result, count = re.subn(pattern, lambda m: m[1] + '{\n' + implementation + '\n}',
                            source, flags=re.S)
    if count != 1:
        raise ValueError(f'Expected one upstream definition of {signature}')
    return result


def adapt_diagnostics(native):
    # Keep failures visible without turning an optional diagnostic into a panic.
    # Only the publisher formats the shared registry buffer, never a read worker.
    native = replace(native, '  panic ("%s", gRootDiagnosticText);',
                     r'  IOLog ("Crd root: %s\n", gRootDiagnosticText);')
    native = replace(native, '  char label[32] = {};', '''  char label[32] = {};
  uint32_t crdReadSeen = 0;
  uint32_t crdReadError = 0;''')
    native = replace(native, '    rootDiagnosticFailure ("root window read failed");',
                     r'''    native_ufs_root_failure = "root window read failed";
    __atomic_store_n (&crdReadError, static_cast<uint32_t> (result), __ATOMIC_RELAXED);
  }
  if (gRootDiagnosticEnabled && !__atomic_exchange_n (&crdReadSeen, 1u, __ATOMIC_RELAXED)) {
    IOLog ("Crd root: %s first completion sector=%llu count=%llu done=%llu status=0x%x\n",
           windowLabel (), static_cast<unsigned long long> (block), static_cast<unsigned long long> (count),
           static_cast<unsigned long long> (done), static_cast<unsigned> (result));''')
    native = replace(native, '  const char *windowLabel () const { return label; }',
                     '''  const char *windowLabel () const { return label; }
  uint32_t lastReadError () const { return __atomic_load_n (&crdReadError, __ATOMIC_RELAXED); }''')
    native = replace(native, 'static bool mediaWithUuidExists (const char *uuid, NativeUfsBlock *window)',
                     'static bool mediaWithUuidExists (const char *uuid, NativeUfsBlock *window, unsigned &candidates)')
    native = replace(native, '        if (!media) break;', '''        if (!media) break;
        ++candidates;''')
    native = replace(native, '        ready = mediaWithUuidExists (uuid, device);',
                     r'''        unsigned candidates = 0;
        ready = mediaWithUuidExists (uuid, device, candidates);
        if (gRootDiagnosticEnabled && (ready || tick % 50 == 0)) {
          IOLog ("Crd root: window=%u %s tick=%u uuid_matches=%u ancestor=%u published=%u "
                 "total_requests=%llu bytes=%llu verified=%llu failures=%llu integrity=%u last_read_error=0x%x\n",
                 index, device->windowLabel (), tick, candidates, ready ? 1u : 0u,
                 static_cast<unsigned> (native_ufs_blocks_published),
                 static_cast<unsigned long long> (__atomic_load_n (&gWindowRequests, __ATOMIC_RELAXED)),
                 static_cast<unsigned long long> (__atomic_load_n (&gWindowBytes, __ATOMIC_RELAXED)),
                 static_cast<unsigned long long> (__atomic_load_n (&native_ufs_verified_blocks, __ATOMIC_RELAXED)),
                 static_cast<unsigned long long> (__atomic_load_n (&native_ufs_block_failures, __ATOMIC_RELAXED)),
                 __atomic_load_n (&native_ufs_integrity_failures, __ATOMIC_RELAXED), device->lastReadError ());
        }''')
    # Properties may be replaced while IOKit matching progresses.
    native = replace(native, '''    OSString *id = OSDynamicCast (OSString, entry->getProperty ("UUID"));
    OSString *bsd = OSDynamicCast (OSString, entry->getProperty (kIOBSDNameKey));''',
                     '''    OSObject *idValue = entry->copyProperty ("UUID");
    OSObject *bsdValue = entry->copyProperty (kIOBSDNameKey);
    OSString *id = OSDynamicCast (OSString, idValue);
    OSString *bsd = OSDynamicCast (OSString, bsdValue);
    IORegistryEntry *parent = entry->copyParentEntry (gIOServicePlane);''')
    native = replace(native, r'uuid=%.36s\n",', r'uuid=%.36s parent=%.32s\n",')
    native = replace(native, '                      id ? id->getCStringNoCopy () : "-");',
                     '''                      id ? id->getCStringNoCopy () : "-",
                      parent ? parent->getMetaClass ()->getClassName () : "-");
    OSSafeReleaseNULL (parent);
    OSSafeReleaseNULL (bsdValue);
    OSSafeReleaseNULL (idValue);''')
    return native


def adapt_isc(native):
    # Keep auxiliary media outside the signed root publication plan. It has
    # no vr_view and cannot satisfy a verified System/App/OS UUID query.
    anchor = 'class NativeUfsBlock : public IOBlockStorageDevice {'
    native = replace(native, anchor, '#include "CrdIsc.h"\n' + anchor)
    native = replace(native, '  char label[32] = {};', '''  char label[32] = {};
  CrdDataOverlay iscStorage;
  CrdDataOverlay *isc = nullptr;
  CrdIscSeed seed;
  bool iscFailed = false;''')
    native = replace(native, '  const char *windowLabel () const', '''  bool configureIsc () {
    if (bytes || online || isc) return false;
    windowLock = IOLockAlloc ();
    if (!windowLock) return false;
    isc = &iscStorage;
    isc->limit = 64ULL << 20;
    bytes = CrdIscSeed::bytes;
    strlcpy (label, "Crd ISC", sizeof (label));
    return true;
  }
  const char *windowLabel () const''')
    native = replace(native, 'if (!bounceFree || !windowLock || !IOBlockStorageDevice::start (provider))',
                     'if ((!isc && !bounceFree) || !windowLock || !IOBlockStorageDevice::start (provider))')
    native = replace(native, '*value = true; return kIOReturnSuccess; }', '*value = !isc; return kIOReturnSuccess; }')
    native = replace(native, 'return const_cast<char *> ("UFS LUN 0 userdata window, read-only");',
                     'return const_cast<char *> (isc ? "ISC volatile RAM" : "UFS LUN 0 userdata window, read-only");')
    native = replace(native, 'void NativeUfsBlock::free ()\n{', '''void NativeUfsBlock::free ()
{
  if (isc) {
    isc->clear ();
    isc = nullptr;
  }''')
    native = replace(native, '  if (buffer->getDirection () != kIODirectionIn) {', r'''  if (isc) {
    if (!online) return kIOReturnNotReady;
    const bool writing = buffer->getDirection () == kIODirectionOut;
    if (!writing && buffer->getDirection () != kIODirectionIn) return kIOReturnBadArgument;
    if (writing && !seed.writable (block * 512, count * 512)) return kIOReturnNotWritable;
    bool oom = false;
    IOLockLock (windowLock);
    const uint64_t actual = iscFailed ? 0 : isc->transfer (seed, buffer, writing, block * 512, count * 512, oom);
    const IOReturn result = actual == count * 512 ? kIOReturnSuccess : (oom ? kIOReturnNoMemory : kIOReturnIOError);
    if (writing && result) iscFailed = true;
    const bool report = !isc->reported && writing && !result;
    if (report) isc->reported = true;
    IOLockUnlock (windowLock);
    if (report || result)
      IOLog ("Crd ISC: write=%u lba=%llu actual=%llu status=0x%x\n", (unsigned)writing,
             (unsigned long long)block, (unsigned long long)actual, (unsigned)result);
    completion->action (completion->target, completion->parameter, result, actual);
    return kIOReturnSuccess;
  }
  if (buffer->getDirection () != kIODirectionIn) {''')
    return replace(native, 'static void publishThread (void *, wait_result_t)\n{', r'''static void publishThread (void *, wait_result_t)
{
  NativeUfsBlock *aux = OSTypeAlloc (NativeUfsBlock);
  const bool attached = aux && aux->init (static_cast<OSDictionary *> (nullptr)) &&
                        aux->configureIsc () && aux->attach (gPendingProvider);
  if (attached && aux->start (gPendingProvider)) {
    IOLog ("Crd ISC: published GPT, %u sparse pages, 64 MiB volatile overlay\n", CrdIscSeed::pages);
  } else {
    if (attached) aux->detach (gPendingProvider);
    IOLog ("Crd ISC: publication failed\n");
  }
  if (aux) aux->release ();''')


def adapt_transport():
    upstream = TREE / 'drivers/ShengUfs'
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for path in upstream.glob('*.h'):
        shutil.copyfile(path, OUTPUT / path.name)
    native = (upstream / 'NativeUfs.cpp').read_text()
    native = '#include "CrdUsbTransport.h"\n' + native
    native = body(native, 'static bool hostBringUp (', '  return crdUsbStart (why);')
    native = body(native, 'static unsigned storeMode (', '  return 0;')
    native = body(native, 'bool NativeUfs::start (', '''  unsigned enabled = 0;
  if (!PE_parse_boot_argn ("crd-usb-root", &enabled, sizeof (enabled)) || enabled != 1 ||
      !OSDynamicCast (IOPlatformExpertDevice, provider)) return false;
  unsigned diagnostic = 0;
  PE_parse_boot_argn ("native-ufs-diagnostics", &diagnostic, sizeof (diagnostic));
  gRootDiagnosticEnabled = diagnostic == 1;
  // startRoot owns the single IOService::start call and its failure unwind.
  return startRoot (provider);''')
    shutil.copyfile(os.environ['CRD_ISC_HEADER'], OUTPUT / 'CrdIscSeed.h')
    native = adapt_isc(adapt_diagnostics(native))
    (OUTPUT / 'NativeUfs.cpp').write_text(native)

    commands = (upstream / 'RootCommands.h').read_text()
    commands = body(commands, 'static IOReturn hostRead4k (', '  return crdUsbRead4k (lun, lba, blocks, dst);')
    commands = body(commands, 'static IOReturn hostWrite4k (', '  return kIOReturnNotWritable;')
    (OUTPUT / 'RootCommands.h').write_text(commands)

    layout = (upstream / 'RootLayout.h').read_text()
    start = layout.index('  gRootDiagnostic.stage = "GPT header";')
    end = layout.index('  gRootDiagnostic.first = layout->userdataFirst;', start)
    layout = layout[:start] + '''  bzero (layout, sizeof (*layout));
  if (!crdUsbRootRange (&layout->userdataFirst, &layout->userdataLast, why)) return false;
''' + layout[end:]
    (OUTPUT / 'RootLayout.h').write_text(layout)


def adapt_ram_block(native):
    native = replace(native, '#include "SparseDisk.h"',
                     '#include "SparseDisk.h"\n#include "CrdDataOverlay.h"')
    native = replace(native, '  bool isBig = false;', '  bool isBig = false;\n  CrdDataOverlay crdData;')
    start = native.index('  if(isBig && !direct) {')
    end = native.index('  if(sparse.pages||isBig){', start)
    if 'return kIOReturnNotReady;' not in native[start:end]:
        raise ValueError('Unexpected packed seed write policy')
    native = native[:start] + '''  bool firstWrite = false;
  if (isBig && !direct) {
    const bool write = buffer->getDirection() == kIODirectionOut;
    actual = crdData.transfer(big, buffer, write, block * 512, bytes, noMemory);
    firstWrite = write && actual == bytes && !crdData.reported;
    if (firstWrite) crdData.reported = true;
    __atomic_fetch_add(write ? &native_ram_block_writes : &native_ram_block_reads, 1, __ATOMIC_RELAXED);
    native_ram_block_resident_bytes = big.resident + crdData.resident;
  } else ''' + native[end:].lstrip()
    native = replace(native, '  completion->action(completion->target, completion->parameter, status, actual);',
                     '''  if (firstWrite) printf("Crd Data: first write completed, volatile %llu bytes\\n", (unsigned long long)actual);
  if (status) printf("Crd Data: block=%llu actual=%llu/%llu status=0x%x\\n",
                     (unsigned long long)block, (unsigned long long)actual, (unsigned long long)bytes, (unsigned)status);
  completion->action(completion->target, completion->parameter, status, actual);''')
    return replace(native, 'void NativeRamBlock::free()\n{', 'void NativeRamBlock::free()\n{\n  crdData.clear();')


def adapt_runtime():
    runtime = (REFERENCE / 'package/SourceStorage.cpp').read_text()
    start = runtime.index('// Starts the log writer')
    end = runtime.index('static const OSMetaClass *storageParent;', start)
    runtime = runtime[:start] + runtime[end:]
    runtime = runtime[:runtime.index('    // The UFS log area exists from here on')] + '}\n'
    runtime = runtime.replace('"SourceStorage: UFS ', '"SourceStorage: Crd USB ')
    (OUTPUT / 'SourceStorage.cpp').write_text(runtime)

    policy = (REFERENCE / 'package/SourceRootPolicies.cpp').read_text()
    # This profile's 17 GiB of APFS windows require slightly over 128 MiB of
    # signed hashes. The signature, key, UUID and block checks are unchanged.
    policy = replace(policy, '128ULL * 1024 * 1024', f'{POLICY_LIMIT}ULL')
    (OUTPUT / 'SourceRootPolicies.cpp').write_text(policy)


def main():
    adapt_transport()
    ram = (TREE / 'drivers/RamBlock/NativeRamBlock.cpp').read_text()
    (OUTPUT / 'NativeRamBlock.cpp').write_text(adapt_ram_block(ram))
    adapt_runtime()
    reference_builder = TREE / 'scripts/build-sheng-source-storage.py'
    script = reference_builder.read_text()
    script = replace(script, "    boot_log_defaults = out / 'BootLogDefaults.c'\n"
                             "    boot_log_defaults.write_text(weak_defaults(device_source('BootLog.c')))\n", '')
    first = script.index('    sources = [base,')
    last = script.index('    if args.check_inputs:', first)
    script = script[:first] + '''    crd = device / 'package/crd-usb'
    adapted = tree / 'build/crd-usb-sources'
    reference = Path(os.environ['CRD_STORAGE_REFERENCE']) / 'package'
    includes += ['-I', str(adapted), '-I', str(crd), '-I', str(ROOT / 'drivers/RamBlock')]
    sources = [base, adapted / 'NativeUfs.cpp', adapted / 'NativeRamBlock.cpp',
               adapted / 'SourceStorage.cpp', adapted / 'SourceRootPolicies.cpp',
               reference / 'SourceRootBinding.cpp', crd / 'CrdUsbTransport.cpp', crd / 'CrdBootLog.cpp',
               crd / 'xhci.c', crd / 'usb_msc.c', ROOT / 'kits/VerifiedRoot/src/verified_root.c',
               ROOT / 'kits/VerifiedRoot/adapters/xnu_crypto.c', anchor]
    latency = None
''' + script[last:]
    script = replace(script, '        if source == base:\n',
                     "        if source in (base, adapted / 'NativeUfs.cpp'):\n")
    script = replace(script, "    (out / 'root-policies.bin').write_bytes(bundle)",
                     f"    if len(bundle) > {POLICY_LIMIT}:\n"
                     "        parser.error('Signed bundle exceeds the Crd handoff limit')\n"
                     "    (out / 'root-policies.bin').write_bytes(bundle)")
    sys.argv = [str(reference_builder), '--device', str(DEVICE), '--policy-dir', os.environ['CRD_ROOT_POLICIES']]
    exec(compile(script, str(reference_builder), 'exec'),
         {'__name__': '__main__', '__file__': str(reference_builder)})


if __name__ == '__main__':
    main()
