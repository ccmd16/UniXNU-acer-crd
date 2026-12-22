#!/usr/bin/env python3
"""Prepare verified policy inputs from the pinned IPSW on the macOS runner."""
import hashlib
from pathlib import Path
import re
import runpy
import struct
import shutil
import subprocess
import sys
import tomllib


# IM4P SHA-256 pins for the k114cap Erase identity of 26C5035r, checked
# against the SHA-384 entries in the original BuildManifest. Static goes first.
TRUST_INPUTS = (
    ('StaticTrustCache', '6bc49e0dffade1c61401fd3e087636627f1ae7eca26df9b8890b1cb78ffb2963'),
    ('Cryptex1,SystemTrustCache', '613d7972025f35c9b22993032fb4643fc7d9df9253778d6cd0734af9a19dff99'),
    ('Cryptex1,AppTrustCache', 'ec5028bf90a6341a267f37356573a007fdbb9b5a2574eb9eae019715b589523c'),
)


def fetch(component):
    output = subprocess.check_output(['./unixnu', 'ipsw', 'fetch', component], text=True)
    return Path(output.strip().splitlines()[-1]).resolve()


def prepare_trust(work):
    inputs = []
    for component, expected in TRUST_INPUTS:
        path = fetch(component)
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f'{component}: unexpected 26C5035r trust cache')
        inputs.append(path)
    subprocess.run([sys.executable, 'scripts/bundle-ipsw-trust.py',
                    work / 'crd.trustcache', *inputs], check=True)


def cache_index(bundle):
    # The pinned framework packs three exact v2 modules, each containing
    # 24-byte records starting with the 20-byte CodeDirectory hash.
    count, *starts = struct.unpack_from('<4I', bundle)
    if count != 3 or starts[0] != 16:
        raise ValueError('invalid TrustCache module directory')
    result = {}
    for name, start, end in zip(('Static', 'System', 'App'), starts, starts[1:] + [len(bundle)]):
        version, entries = struct.unpack_from('<I16xI', bundle, start)
        if version != 2 or not entries or start + 24 * (1 + entries) != end:
            raise ValueError('invalid TrustCache module ' + name)
        for pos in range(start + 24, end, 24):
            result[bundle[pos:pos + 20].hex()] = name
    return result


def signature_cache(component, index):
    for arch in ('arm64e', 'arm64'):
        info = subprocess.run(['/usr/bin/codesign', '--display', '--verbose=4', '--arch', arch,
                               component], capture_output=True, text=True)
        match = re.search(r'^CDHash=([a-fA-F0-9]{40})$', info.stderr, re.MULTILINE)
        if not info.returncode and match:
            return arch, index.get(match[1].lower())
    return 'unknown', None


def audit_boot_signatures(system, index):
    # Use the framework's read-only attachment. Never follow an absolute
    # image symlink into the host filesystem, or execute guest programs.
    mount = runpy.run_path('scripts/make-macos-data-seed.py')['os_mount']
    paths = ('sbin/launchd', 'sbin/mount', 'usr/lib/dyld',
             'System/Library/Filesystems/apfs.fs/Contents/Resources/apfs_boot_util',
             'System/Library/CoreServices/loginwindow.app/Contents/MacOS/loginwindow',
             'System/Library/PrivateFrameworks/SkyLight.framework/Versions/A/Resources/WindowServer')
    with mount(system) as root:
        root = root.resolve()
        for rel in paths:
            component = (root / rel).resolve()
            if not component.is_relative_to(root) or not component.is_file():
                if rel == 'sbin/launchd':
                    raise ValueError('missing launchd on verified OS image')
                print('Crd signature: not in base image', rel)
                continue
            arch, cache = signature_cache(component, index)
            print('Crd signature membership:', rel, arch, cache or 'no match')
            result = subprocess.run(['/usr/bin/codesign', '--verify', '--strict',
                                     '--all-architectures', component], capture_output=True, text=True)
            print('Crd signature:', rel, 'codesign rc', result.returncode, result.stderr.strip()[:256])
            if result.returncode:
                if (rel.endswith('/loginwindow') and
                        'resource envelope is obsolete (custom omit rules)' in result.stderr):
                    # Report both results for this stock OS bundle. Never re-sign
                    # or relax guest policy, even on a host-only strict warning.
                    baseline = subprocess.run(['/usr/bin/codesign', '--verify', '--all-architectures',
                                               component], capture_output=True, text=True)
                    print('Crd signature: loginwindow standard verification rc', baseline.returncode,
                          baseline.stderr.strip()[:256])
                    legacy = 'resource envelope is obsolete (custom omit rules)'
                    if cache and (not baseline.returncode or legacy in baseline.stderr):
                        print('::warning::loginwindow bundle resource policy unresolved. '
                              'Pinned OS digest and original TrustCache CDHash matched. '
                              'Runtime launch is unverified.')
                        continue
                raise ValueError('signature verification failed for ' + rel)


def main(tree, work):
    sys.path.insert(0, str(Path.cwd() / 'scripts'))
    from unixnu.ipsw import decrypt_aea

    with Path('profiles/os/macos-27.3-26C5035r/profile.toml').open('rb') as profile:
        pins = tomllib.load(profile)['root']
    prepare_trust(work)
    windows = []
    for name, component in (('OS', 'OS'), ('SystemOS', 'Cryptex1,SystemOS'), ('App', 'Cryptex1,AppOS')):
        image = fetch(component)
        if image.suffix == '.aea':
            image = decrypt_aea(image)
        with image.open('rb') as data:
            sha256 = hashlib.file_digest(data, 'sha256').hexdigest()
        key = name.lower()
        if sha256 != pins[f'{key}_image_sha256']:
            raise ValueError(f'{name}: IPSW image digest differs from the pinned Crd profile')
        windows += ['--window', f'{name}={image}:{pins[f"{key}_volume_uuid"]}']
        if name == 'OS':
            system = image

    audit_boot_signatures(system, cache_index((work / 'crd.trustcache').read_bytes()))
    policies = work / 'crd-root-policies'
    subprocess.run([sys.executable, str(tree / 'scripts/make-root-policies.py'), '--tree', str(tree),
                    '--output', str(policies), *windows], check=True)
    for name in ('OS', 'SystemOS', 'App'):
        manifest = tree / f'build/verified-root-{name}/manifest.bin'
        shutil.copyfile(manifest, policies / name / manifest.name)

    subprocess.run(['sudo', sys.executable, 'scripts/make-macos-data-seed.py', str(system),
                    str(work / 'crd-data.dbr'), '--gib', '64',
                    '--volume-uuid', 'D6B9737F-DDF2-4D54-B58C-0C465914AA11'], check=True)


if __name__ == '__main__':
    main(*(Path(path).resolve() for path in sys.argv[1:]))
