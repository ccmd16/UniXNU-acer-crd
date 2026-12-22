#!/usr/bin/env python3
"""Assemble a Stage 1 FAT32 ESP bundle (UniXNU.efi, DarwinBoot.efi, kernel.macho, ADT, unixnu.toml)."""
import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import zipfile
import secrets
from crd_contract import check_adt, checked_args
from pathlib import Path

# Exact, unchanged Static + System + App bundle from the 26C5035r Erase identity.
TRUST_SHA256 = '002db2e6ee9000c891bad43247bfa9c55ad6d3b2ee62e6c0b9e1965e78926da6'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--unixnu-root', required=True, type=Path)
    parser.add_argument('--device-root', required=True, type=Path)
    parser.add_argument('--unixnu-efi', required=True, type=Path)
    parser.add_argument('--darwinboot-efi', required=True, type=Path)
    parser.add_argument('--kernel', required=True, type=Path)
    parser.add_argument('--root-policies', type=Path)
    parser.add_argument('--data-seed', type=Path)
    parser.add_argument('--trust-cache', type=Path)
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--unique-chip-id', default=hex(secrets.randbits(63) + 1))
    args = parser.parse_args()
    if not all((args.root_policies, args.data_seed, args.trust_cache)):
        parser.error('all three verified USB inputs required')
    trust = args.trust_cache.read_bytes()
    if hashlib.sha256(trust).hexdigest() != TRUST_SHA256:
        parser.error('Wrong, reordered or incomplete 26C5035r trust cache bundle')
    with args.kernel.open('rb') as kernel, args.root_policies.open('rb') as policies, args.data_seed.open('rb') as seed:
        mach_magic, cpu, _, kind = struct.unpack('<4I', kernel.read(16))
        if (mach_magic, cpu, kind) != (0xfeedfacf, 0x100000c, 12):
            parser.error('USB root requires the prelinked arm64 fileset')
        if struct.unpack('<8sQQQ', policies.read(32)) != (b'VROOTB01', 1, 3, args.root_policies.stat().st_size):
            parser.error('USB root requires a complete three-volume policy bundle')
        if seed.read(8) != b'DBRDISK1':
            parser.error('USB root requires a packed Data seed')

    unixnu_root = args.unixnu_root.resolve()
    device_root = args.device_root.resolve()
    out_dir = args.output_dir.resolve()
    esp_dir = out_dir / 'esp'
    if esp_dir.exists():
        parser.error('use a new output directory')

    boot_dir = esp_dir / 'EFI/BOOT'
    payloads_dir = esp_dir / 'EFI/UniXNU/Payloads'
    boot_dir.mkdir(parents=True, exist_ok=True)
    payloads_dir.mkdir(parents=True, exist_ok=True)

    dts_path = device_root / 'dts/acer_crd.dts'
    dtb_path = out_dir / 'acer_crd.dtb'
    subprocess.run(
        ['dtc', '-q', '-I', 'dts', '-O', 'dtb', '-i', str(dts_path.parent), '-o', str(dtb_path), str(dts_path)],
        check=True,
    )

    status_json = subprocess.check_output(
        [sys.executable, str(unixnu_root / 'unixnu'), 'status', '-D', str(device_root), '--json'],
        text=True,
    )
    board_config = json.loads(status_json)['board']

    sys.path.insert(0, str(unixnu_root / 'scripts'))
    from unixnu import devicetree  # noqa: E402

    adt_bytes = devicetree.generate(dtb_path, board_config, unique_chip_id=args.unique_chip_id,
                                   root_policies=True, data=True, trust=True)

    shutil.copy2(args.unixnu_efi, boot_dir / 'BOOTAA64.EFI')
    shutil.copy2(args.darwinboot_efi, payloads_dir / 'DarwinBoot.efi')

    payload_cfg = board_config.get('payload', {})
    check_adt(adt_bytes)
    kernel_args = checked_args(" ".join(payload_cfg["kernel_args"]) + " native-source-storage=1 crd-usb-root=1")
    (payloads_dir / "kernel.macho.trustcache").write_bytes(trust)
    shutil.copy2(args.root_policies, payloads_dir / "kernel.macho.vroot")
    shutil.copy2(args.data_seed, payloads_dir / "scratch-data.img")
    (esp_dir / "EFI/UniXNU/acer-crd.tag").write_bytes(b"CRDESP01")
    seal_script = unixnu_root / 'scripts/seal-source-crypto-kernel.py'
    seal_env = dict(
        os.environ,
        UNIXNU_XNU_ARCH='arm64e',
        UNIXNU_IOS_VERSION=str(board_config.get('os', {}).get('ios_version', '27.0')),
    )
    kernel_dst = payloads_dir / "kernel.macho"
    shutil.copy2(args.kernel, kernel_dst)
    (payloads_dir / "kernel.macho.adt").write_bytes(adt_bytes)
    subprocess.run([sys.executable, str(seal_script), str(kernel_dst), "--kernel-args", kernel_args],
                   env=seal_env, check=True)
    title = payload_cfg.get('title', 'UniXNU macOS 27.3 (Acer CRD)')
    unixnu_toml = (
        'version = 1\n'
        '[boot]\n'
        'timeout = 8\n'
        'connect_all = false\n'
        'default = "xnu"\n'
        '[kits]\n'
        'autoload = false\n'
        '[[driver]]\n'
        'path = "Payloads/DarwinBoot.efi"\n'
        '[[entry]]\n'
        'id = "xnu"\n'
        f'title = {json.dumps(title)}\n'
        'type = "xnu"\n'
        'path = "Payloads/kernel.macho"\n'
        'initrd = "Payloads/scratch-data.img"\n'
        f'args = {json.dumps(kernel_args)}\n'
        '[[entry]]\n'
        'id = "reset"\n'
        'title = "Restart"\n'
        'type = "action"\n'
        'action = "reset"\n'
    )
    (esp_dir / 'EFI/UniXNU/unixnu.toml').write_bytes(unixnu_toml.encode())
    helpers = ["crd_contract.py", "read-crd-boot-log.py", "build-usb-root.py"]
    for helper in helpers:
        shutil.copy2(device_root / "tools" / helper, out_dir / helper)
    shutil.copy2(device_root / "docs/owner.md", out_dir / "START-HERE.md")
    profile = unixnu_root / "profiles/os/macos-27.3-26C5035r/profile.toml"
    shutil.copy2(profile, out_dir / "profile.toml")
    files = sorted(p for p in [out_dir / "START-HERE.md", out_dir / "profile.toml", *(out_dir / h for h in helpers),
                               *esp_dir.rglob("*")] if p.is_file())
    hashes = {}
    for path in files:
        with path.open('rb') as stream:
            hashes[path.relative_to(out_dir).as_posix()] = hashlib.file_digest(stream, 'sha256').hexdigest()
    manifest = {
        'boot_args': kernel_args,
        'usb_root_extent_required': True,
        'ready_to_write': False,
        'source_commit': os.getenv('GITHUB_SHA', 'local'),
        'boot_args_bytes': len(kernel_args.encode('ascii')),
        'unique_chip_id': args.unique_chip_id,
        'files': {p.relative_to(out_dir).as_posix(): p.stat().st_size for p in files},
        'sha256': hashes,
    }
    manifest_path = out_dir / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')

    artifact = 'acer-crd-usb-root-esp'
    zip_path = out_dir / f'{artifact}.zip'
    with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for path in [manifest_path, *files]:
            zf.write(path, path.relative_to(out_dir).as_posix())

    with zipfile.ZipFile(zip_path) as zf:
        for name, expected in hashes.items():
            with zf.open(name) as stream:
                actual = hashlib.file_digest(stream, 'sha256').hexdigest()
            if actual != expected:
                raise SystemExit(f'ESP archive hash mismatch: {name}')
        if zf.read('manifest.json') != manifest_path.read_bytes():
            raise SystemExit('ESP archive manifest mismatch')
    print(f'Verified {len(files)} files in {zip_path.name} ({zip_path.stat().st_size} bytes)')
    print(json.dumps(manifest, indent=2))


if __name__ == '__main__':
    main()
