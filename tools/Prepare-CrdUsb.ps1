[CmdletBinding()]
param(
    [string]$Bundle = $PSScriptRoot,
    [ValidatePattern('^[A-Za-z]$')][string]$EspLetter,
    [ValidatePattern('^[A-Za-z]$')][string]$DataLetter,
    [switch]$Apply,
    [string]$TargetToken
)

$script:CrdBlock = 4096
$script:CrdLogBlocks = 1027
$script:CrdEspType = '{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}'
$script:CrdBasicType = '{ebd0a0a2-b9e5-4433-87c0-68b6b72699c7}'
$script:CrdMsrType = '{e3c9e316-0b5c-4db8-817d-f92df00215ae}'
$script:CrdTrustPin = '002db2e6ee9000c891bad43247bfa9c55ad6d3b2ee62e6c0b9e1965e78926da6'
$script:CrdRootPins = [ordered]@{
    OS = '40d8282eb8650da9b4d7437a981764c48d47ee4bdc5b8b362248f25ecbce0e70'
    SystemOS = '14330ed990fe7022114b10718f4defe3049d49b6e5d52fd3ac71a487541cd1f3'
    App = '797bb1e07e354e80e75d3be2658d8f586b343dbdc05cb93cb880e772ab0d23d1'
}
$script:CrdEspFiles = @(
    'BOOT/BOOTAA64.EFI',
    'UniXNU/unixnu.toml',
    'UniXNU/acer-crd.tag',
    'UniXNU/Payloads/DarwinBoot.efi',
    'UniXNU/Payloads/kernel.macho',
    'UniXNU/Payloads/kernel.macho.adt',
    'UniXNU/Payloads/kernel.macho.crypto-hmac.json',
    'UniXNU/Payloads/kernel.macho.trustcache',
    'UniXNU/Payloads/kernel.macho.vroot',
    'UniXNU/Payloads/scratch-data.img'
)

function ConvertTo-CrdHex([byte[]]$Bytes) {
    return [BitConverter]::ToString($Bytes).Replace('-', '').ToLowerInvariant()
}

function Get-CrdByteHash([byte[]]$Bytes, [int]$Length) {
    $hash = [Security.Cryptography.SHA256]::Create()
    try { return ConvertTo-CrdHex ($hash.ComputeHash($Bytes, 0, $Length)) }
    finally { $hash.Dispose() }
}

function Assert-CrdBootArgs([string]$Line, [switch]$Bound) {
    if ($Line -cnotmatch '^[A-Za-z0-9=_,./:+-]+( [A-Za-z0-9=_,./:+-]+)*\z') {
        throw 'Invalid characters or spacing in the boot arguments.'
    }
    $tokens = $Line.Split(' ')
    $keys = @($tokens | ForEach-Object { ($_ -split '=', 2)[0] })
    if (($keys | Select-Object -Unique).Count -ne $keys.Count) { throw 'Duplicate boot argument.' }
    foreach ($required in @('-v', 'vc-text=1', 'window-auto=0', 'native-source-storage=1', 'crd-usb-root=1')) {
        if ($tokens -cnotcontains $required) { throw "Missing boot argument: $required" }
    }
    if ($keys -match '^(gpu|fb-|crd-port|crd-xhci|timebase-|yoga|offline-)' -or
        (!$Bound -and $keys -match '^crd-usb-(root-|log-)')) {
        throw 'Unexpected display, firmware or disk argument in the ESP bundle.'
    }
    $reserved = 80 # EFI appends the measured timer frequency and matched USB route.
    if (!$Bound) {
        $reserved += (' crd-usb-root-lba=4294967295 crd-usb-root-sectors=4294967295' +
            ' crd-usb-log-lba=4294967295 crd-usb-log-id=ffffffffffffffffffffffffffffffff').Length
    }
    if ($Line.Length + $reserved -gt 1023) { throw 'Boot arguments exceed the loader capacity.' }
}

function Get-CrdBundleFile([string]$Root, [string]$Relative) {
    $current = $Root
    foreach ($part in $Relative.Split('/')) {
        if ($part -notmatch '^[A-Za-z0-9_-][A-Za-z0-9_.-]*[A-Za-z0-9_-]$' -or
            $part -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)') {
            throw "Invalid bundle path: $Relative"
        }
        $current = [IO.Path]::Combine($current, $part)
        if ([IO.File]::GetAttributes($current) -band [IO.FileAttributes]::ReparsePoint) {
            throw "Bundle paths must be regular files and directories: $Relative"
        }
    }
    if (![IO.File]::Exists($current)) { throw "Missing bundle file: $Relative" }
    return $current
}

function Read-CrdBundle([string]$Path) {
    $dir = Get-Item -LiteralPath $Path -Force
    if (!$dir.PSIsContainer -or ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Bundle must be an extracted directory.'
    }
    $root = $dir.FullName
    $manifestFile = Get-CrdBundleFile $root 'manifest.json'
    $manifest = [IO.File]::ReadAllText($manifestFile) | ConvertFrom-Json
    if ($manifest.usb_root_extent_required -isnot [bool] -or !$manifest.usb_root_extent_required -or
        $manifest.ready_to_write -isnot [bool] -or $manifest.ready_to_write -or
        $manifest.source_commit -cnotmatch '^(?:[0-9a-f]{40}|local)$' -or
        $manifest.boot_args -isnot [string] -or $manifest.boot_args_bytes -ne $manifest.boot_args.Length) {
        throw 'Unexpected Acer CRD manifest.'
    }
    Assert-CrdBootArgs $manifest.boot_args
    $digests = @($manifest.sha256.PSObject.Properties)
    $sizes = @($manifest.files.PSObject.Properties)
    if ($digests.Count -ne $sizes.Count) { throw 'Bundle inventory and digest list differ.' }
    $esp = @{}
    foreach ($digest in $digests) {
        $name = $digest.Name
        $size = $manifest.files.PSObject.Properties[$name]
        if (!$size -or $size.Name -cne $name -or $size.Value -isnot [ValueType] -or
            $size.Value -le 0 -or $digest.Value -cnotmatch '^[a-f0-9]{64}$') {
            throw "Missing or invalid manifest entry: $name"
        }
        $file = Get-CrdBundleFile $root $name
        if ([IO.FileInfo]::new($file).Length -ne $size.Value -or
            (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ine $digest.Value) {
            throw "Bundle digest or size mismatch: $name"
        }
        if ($name.StartsWith('esp/')) {
            if (!$name.StartsWith('esp/EFI/')) { throw "Unexpected ESP entry: $name" }
            $relative = $name.Substring(8)
            if ($size.Value -gt [uint32]::MaxValue -or $script:CrdEspFiles -cnotcontains $relative -or
                $esp.ContainsKey($relative)) {
                throw "Unexpected ESP entry: $name"
            }
            $esp[$relative] = [pscustomobject]@{ Path = $file; Hash = $digest.Value; Size = $size.Value }
        }
    }
    if ($esp.Count -ne $script:CrdEspFiles.Count -or
        $esp['UniXNU/Payloads/kernel.macho.trustcache'].Hash -cne $script:CrdTrustPin -or
        $esp['UniXNU/acer-crd.tag'].Size -ne 8 -or
        [IO.File]::ReadAllText($esp['UniXNU/acer-crd.tag'].Path) -cne 'CRDESP01') {
        throw 'Missing payload, wrong Acer CRD marker or unexpected pinned 26C5035r trust cache.'
    }
    $menu = [IO.File]::ReadAllText($esp['UniXNU/unixnu.toml'].Path)
    $argLine = 'args = "' + $manifest.boot_args + '"'
    $assignments = [regex]::Matches($menu, '(?m)^\s*args\s*=[^\r\n]*')
    if ($assignments.Count -ne 1 -or $assignments[0].Value.Trim() -cne $argLine) {
        throw 'The menu boot arguments do not match the manifest.'
    }
    return [pscustomobject]@{ Files = $esp; Args = $manifest.boot_args; Menu = $menu; Commit = $manifest.source_commit }
}

function Assert-CrdDisk($Disk) {
    $name = "$($Disk.FriendlyName) $($Disk.Manufacturer) $($Disk.Model) $($Disk.SerialNumber) $($Disk.UniqueId)"
    if (!$Disk.Number -or
        $Disk.BusType -ne 'USB' -or $Disk.IsBoot -or $Disk.IsSystem -or $Disk.IsOffline -or $Disk.IsReadOnly -or
        $name -match 'think[\s_-]*plus' -or $Disk.LogicalSectorSize -ne 512 -or
        $Disk.Size -le 1MB -or $Disk.Size -gt ([uint64][uint32]::MaxValue * 512) -or $Disk.Size % 512 -ne 0 -or
        ([string]::IsNullOrWhiteSpace($Disk.SerialNumber) -and [string]::IsNullOrWhiteSpace($Disk.UniqueId))) {
        throw 'Select an identifiable external writable USB disk with 512-byte sectors, below 2 TiB.'
    }
}

function Assert-CrdPartition($Disk, $Part, $Volume, [string]$Letter, [switch]$Data, [switch]$Full) {
    if ($Part.DiskNumber -ne $Disk.Number -or $Part.DriveLetter -ne $Letter -or
        $Volume.DriveLetter -ne $Letter -or $Part.IsBoot -or $Part.IsSystem -or $Part.IsReadOnly -or
        $Part.IsOffline -or $Part.IsShadowCopy -or $Part.Offset -lt 1MB -or $Part.Size -le 0 -or
        $Part.Offset % 512 -ne 0 -or $Part.Size % 512 -ne 0 -or $Part.Offset + $Part.Size -gt $Disk.Size -or
        $Volume.FileSystemLabel -match 'think[\s_-]*plus') {
        throw "Drive ${Letter}: is not an eligible partition on the selected USB disk."
    }
    if ($Data) {
        if ($Disk.PartitionStyle -ne 'GPT' -or $Part.GptType -ne $script:CrdBasicType -or
            $Volume.FileSystem -ne 'exFAT' -or $Volume.AllocationUnitSize -lt 4096) {
            throw "Drive ${Letter}: must be a pre-partitioned GPT exFAT basic data volume."
        }
    } else {
        $allowedGpt = $Part.GptType -eq $script:CrdEspType -or
            (!$Full -and $Part.GptType -eq $script:CrdBasicType)
        $allowedMbr = !$Full -and $Disk.PartitionStyle -eq 'MBR' -and $Part.MbrType -in @(11, 12)
        if ($Volume.FileSystem -ne 'FAT32' -or
            !(($Disk.PartitionStyle -eq 'GPT' -and $allowedGpt) -or $allowedMbr)) {
            throw "Drive ${Letter}: must be FAT32 with the required partition type."
        }
    }
    if ($Volume.Path -notmatch '^\\\\\?\\Volume\{[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\}\\\z' -or
        $Part.AccessPaths -notcontains $Volume.Path) {
        throw "Cannot bind drive ${Letter}: to an unambiguous Windows volume GUID."
    }
}

function Get-CrdTarget([string]$Esp, [string]$Data) {
    $windows = [IO.Path]::GetPathRoot([Environment]::SystemDirectory)
    if ($windows -notmatch '^[A-Za-z]:\\$') { throw 'Cannot identify the Windows disk safely.' }
    $windowsLetter = $windows.Substring(0, 1)
    if ($Esp -eq $windowsLetter -or $Data -eq $windowsLetter) { throw 'The Windows volume is forbidden.' }
    $espMatches = @(Get-Partition -DriveLetter $Esp)
    if ($espMatches.Count -ne 1) { throw 'The selected FAT32 drive letter must identify exactly one partition.' }
    $espPart = $espMatches[0]
    $diskMatches = @(Get-Disk -Number $espPart.DiskNumber)
    if ($diskMatches.Count -ne 1) { throw 'The selected partition must identify exactly one disk.' }
    $disk = $diskMatches[0]
    Assert-CrdDisk $disk
    $espMatches = @(Get-Volume -DriveLetter $Esp)
    if ($espMatches.Count -ne 1) { throw 'The selected FAT32 drive letter must identify exactly one volume.' }
    $espVol = $espMatches[0]
    Assert-CrdPartition $disk $espPart $espVol $Esp -Full:([bool]$Data)
    $dataVol = $null
    $dataPart = $null
    $allowed = @($espPart.PartitionNumber)
    if ($Data) {
        $dataMatches = @(Get-Partition -DriveLetter $Data)
        if ($dataMatches.Count -ne 1) { throw 'The selected exFAT drive letter must identify exactly one partition.' }
        $dataPart = $dataMatches[0]
        if ($dataPart.DiskNumber -ne $disk.Number) { throw 'Both letters must be on the same USB disk.' }
        $dataMatches = @(Get-Volume -DriveLetter $Data)
        if ($dataMatches.Count -ne 1) { throw 'The selected exFAT drive letter must identify exactly one volume.' }
        $dataVol = $dataMatches[0]
        Assert-CrdPartition $disk $dataPart $dataVol $Data -Data
        if ($dataVol.Path -eq $espVol.Path -or
            ($dataPart.Offset -lt $espPart.Offset + $espPart.Size -and
             $espPart.Offset -lt $dataPart.Offset + $dataPart.Size)) {
            throw 'The EFI and data partitions overlap.'
        }
        $allowed += $dataPart.PartitionNumber
    }
    $parts = @(Get-Partition -DiskNumber $disk.Number)
    foreach ($number in $allowed) {
        if (@($parts | Where-Object PartitionNumber -eq $number).Count -ne 1) {
            throw 'The selected partition could not be matched to the confirmed USB disk.'
        }
    }
    foreach ($part in $parts) {
        if ($part.IsSystem -or $part.IsBoot -or $part.DriveLetter -eq $windowsLetter -or
            ($part.PartitionNumber -notin $allowed -and
             !($disk.PartitionStyle -eq 'GPT' -and $part.GptType -eq $script:CrdMsrType -and !$part.AccessPaths))) {
            throw 'The selected USB contains a system or unexpected partition.'
        }
    }
    $identity = @($disk.Number, $disk.FriendlyName, $disk.SerialNumber, $disk.UniqueId, $disk.Path,
        $disk.Guid, $disk.Signature, $disk.Size, $espVol.Path, $espPart.Offset, $espPart.Size,
        $dataVol.Path, $dataPart.Offset, $dataPart.Size) | ConvertTo-Json -Compress
    $identityBytes = [Text.Encoding]::UTF8.GetBytes($identity)
    $token = Get-CrdByteHash $identityBytes $identityBytes.Length
    return [pscustomobject]@{ Disk = $disk; Esp = $espVol; Data = $dataVol; DataPart = $dataPart; Token = $token }
}

function Assert-CrdEmpty([string]$Root, [string[]]$Allowed = @()) {
    foreach ($entry in [IO.Directory]::EnumerateFileSystemEntries($Root)) {
        $name = [IO.Path]::GetFileName($entry)
        $attrs = [IO.File]::GetAttributes($entry)
        if ($name -eq 'System Volume Information' -and ($attrs -band [IO.FileAttributes]::Directory) -and
            !($attrs -band [IO.FileAttributes]::ReparsePoint)) { continue }
        if ($name -notin $Allowed -or ($attrs -band [IO.FileAttributes]::ReparsePoint)) {
            throw "USB partition is not reserved for this new deployment: $name"
        }
    }
}

function Initialize-CrdNative {
    if ('CrdUsb.ReadOnlyMedia' -as [type]) { return }
    Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using Microsoft.Win32.SafeHandles;

namespace CrdUsb {
    public static class ReadOnlyMedia {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern SafeFileHandle CreateFile(string name, uint access, uint share,
            IntPtr security, uint disposition, uint flags, IntPtr template);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool DeviceIoControl(SafeFileHandle file, uint code, byte[] input,
            int inputSize, [Out] byte[] output, int outputSize, out int returned, IntPtr overlapped);

        public static FileStream OpenDisk(uint disk, long expectedLength) {
            if (disk == 0) throw new IOException("Disk 0 is forbidden.");
            const uint GenericRead = 0x80000000, OpenExisting = 3, ShareReadWrite = 3;
            var handle = CreateFile(@"\\.\PhysicalDrive" + disk, GenericRead, ShareReadWrite,
                IntPtr.Zero, OpenExisting, 0, IntPtr.Zero);
            try {
                if (handle.IsInvalid) throw new Win32Exception();
                var output = new byte[8];
                int used;
                const uint GetLength = 0x0007405c;
                if (!DeviceIoControl(handle, GetLength, null, 0, output, output.Length, out used, IntPtr.Zero))
                    throw new Win32Exception();
                if (used != 8 || BitConverter.ToInt64(output, 0) != expectedLength)
                    throw new IOException("USB size changed after validation.");
                return new FileStream(handle, FileAccess.Read, 4096, false);
            } catch {
                handle.Dispose();
                throw;
            }
        }

        public static long[] GetExtent(FileStream file) {
            var input = new byte[8]; // Starting VCN = 0.
            var output = new byte[32]; // One extent; ERROR_MORE_DATA means fragmented.
            int used;
            const uint GetRetrievalPointers = 0x00090073;
            if (!DeviceIoControl(file.SafeFileHandle, GetRetrievalPointers, input, input.Length,
                                 output, output.Length, out used, IntPtr.Zero)) {
                int error = Marshal.GetLastWin32Error();
                if (error == 234) throw new IOException("USB file has multiple extents.");
                throw new Win32Exception(error);
            }
            if (used != 32 || BitConverter.ToUInt32(output, 0) != 1 || BitConverter.ToInt64(output, 8) != 0)
                throw new IOException("USB file lacks a single extent starting at VCN 0.");
            return new long[] { BitConverter.ToInt64(output, 24), BitConverter.ToInt64(output, 16) };
        }

        public static byte[] ReadAt(Stream stream, long offset, int count) {
            var bytes = new byte[count];
            stream.Position = offset;
            ReadExact(stream, bytes, count);
            return bytes;
        }

        public static string HashAt(Stream stream, long offset, long size) {
            var bytes = new byte[1024 * 1024];
            stream.Position = offset;
            using (var hash = SHA256.Create()) {
                while (size > 0) {
                    int count = (int)Math.Min(size, bytes.Length);
                    ReadExact(stream, bytes, count);
                    hash.TransformBlock(bytes, 0, count, bytes, 0);
                    size -= count;
                }
                hash.TransformFinalBlock(bytes, 0, 0);
                return BitConverter.ToString(hash.Hash).Replace("-", "").ToLowerInvariant();
            }
        }

        private static void ReadExact(Stream stream, byte[] bytes, int count) {
            for (int start = 0; start < count;) {
                int read = stream.Read(bytes, start, count - start);
                if (read == 0) throw new EndOfStreamException("Short USB read.");
                start += read;
            }
        }
    }
}
'@
}

function Read-CrdExfat([byte[]]$Boot, [uint64]$PartitionOffset, [uint64]$PartitionSize, [uint64]$AllocationUnit) {
    if ($Boot.Length -ne 512 -or [Text.Encoding]::ASCII.GetString($Boot, 3, 8) -cne 'EXFAT   ' -or
        $Boot[108] -ne 9 -or $Boot[109] -lt 3 -or $Boot[109] -gt 16 -or
        [BitConverter]::ToUInt16($Boot, 510) -ne 0xaa55 -or (512L -shl $Boot[109]) -ne $AllocationUnit) {
        throw 'The selected USB partition did not return the expected exFAT boot geometry.'
    }
    $partLba = [BitConverter]::ToUInt64($Boot, 64)
    $volumeSectors = [BitConverter]::ToUInt64($Boot, 72)
    $fat = [BitConverter]::ToUInt32($Boot, 80)
    $fatLength = [BitConverter]::ToUInt32($Boot, 84)
    $heap = [BitConverter]::ToUInt32($Boot, 88)
    $clusters = [BitConverter]::ToUInt32($Boot, 92)
    if ($partLba -ne $PartitionOffset / 512 -or $volumeSectors -gt $PartitionSize / 512 -or
        $fat -lt 24 -or !$fatLength -or $Boot[110] -ne 1 -or $heap -lt ([uint64]$fat + $fatLength) -or
        !$clusters -or $heap + [uint64]$clusters * ($AllocationUnit / 512) -gt $volumeSectors) {
        throw 'The exFAT cluster heap does not fit the selected partition.'
    }
    # Windows retrieval-pointer LCN 0 is the first exFAT heap cluster (on-disk cluster 2).
    return [pscustomobject]@{ Base = $PartitionOffset + $heap * 512L; ClusterBytes = $AllocationUnit; Clusters = $clusters }
}

function Get-CrdRange($Geometry, [long[]]$Extent, [long]$Size) {
    $lcn, $count = $Extent
    if ($Extent.Length -ne 2 -or $lcn -lt 0 -or $count -le 0 -or
        $lcn -ge $Geometry.Clusters -or $count -gt $Geometry.Clusters - $lcn -or
        $Size -le 0 -or $Size % 4096 -ne 0 -or
        $count -ne [Math]::Ceiling($Size / $Geometry.ClusterBytes)) {
        throw 'The file must have one correctly sized, fully allocated extent within the exFAT heap.'
    }
    $offset = [long]($Geometry.Base + $lcn * $Geometry.ClusterBytes)
    if ($offset -lt 1MB -or $offset % 4096 -ne 0) { throw 'USB file offset must be 4 KiB aligned.' }
    return [pscustomobject]@{ Offset = $offset; Lba = [uint32]($offset / 512); Sectors = [uint32]($Size / 512) }
}

function Read-CrdRoot([byte[]]$Header, [long]$Length) {
    if ($Header.Length -ne 4096 -or [Text.Encoding]::ASCII.GetString($Header, 0, 8) -cne 'SHNGROOT' -or
        [BitConverter]::ToUInt32($Header, 8) -ne 1 -or [BitConverter]::ToUInt32($Header, 12) -ne 3 -or
        [BitConverter]::ToUInt64($Header, 16) -ne $Length -or
        (Get-CrdByteHash $Header 4064) -cne (ConvertTo-CrdHex $Header[4064..4095])) {
        throw 'Invalid root-windows.img header or header checksum.'
    }
    $position = 1MB
    $entry = 24
    foreach ($name in $script:CrdRootPins.Keys) {
        $label = [Text.Encoding]::ASCII.GetString($Header, $entry, 32).TrimEnd([char]0)
        $offset = [BitConverter]::ToUInt64($Header, $entry + 32)
        $size = [BitConverter]::ToUInt64($Header, $entry + 40)
        $digest = ConvertTo-CrdHex $Header[($entry + 56)..($entry + 87)]
        if ($name -cne $label -or $position -ne $offset -or $size -le 0 -or $size % 512 -ne 0 -or
            $offset -gt $Length -or $size -gt $Length - $offset -or
            [BitConverter]::ToUInt32($Header, $entry + 48) -ne 512 -or
            [BitConverter]::ToUInt32($Header, $entry + 52) -ne 1 -or
            $digest -cne $script:CrdRootPins[$name]) {
            throw "Invalid or unpinned root window: $name"
        }
        [pscustomobject]@{ Name = $name; Offset = $offset; Size = $size; Hash = $digest }
        $entry += 128
        $position += [long][Math]::Ceiling($size / 1MB) * 1MB
    }
    if ($position -ne $Length) { throw 'The root image length does not match its padded windows.' }
}

function New-CrdLogBinding([string]$ArgsLine, [uint32]$DiskSectors, $Root, $Log, [byte[]]$Identity) {
    $logSectors = $script:CrdLogBlocks * 8
    $rootEnd = [uint64]$Root.Lba + $Root.Sectors
    $logEnd = [uint64]$Log.Lba + $logSectors
    if ($Identity.Length -ne 16 -or !($Identity -ne 0) -or $Root.Lba -lt 2048 -or $Log.Lba -lt 2048 -or
        $Root.Sectors -le 0 -or $Log.Sectors -ne $logSectors -or
        ($Root.Lba -bor $Root.Sectors -bor $Log.Lba) % 8 -ne 0 -or
        $rootEnd -gt $DiskSectors -or $logEnd -gt $DiskSectors -or
        ($rootEnd -gt $Log.Lba -and $logEnd -gt $Root.Lba)) {
        throw 'Unsafe USB root and log binding.'
    }
    $id = ConvertTo-CrdHex $Identity
    $bootArgs = "$ArgsLine crd-usb-root-lba=$($Root.Lba) crd-usb-root-sectors=$($Root.Sectors)" +
        " crd-usb-log-lba=$($Log.Lba) crd-usb-log-id=$id"
    Assert-CrdBootArgs $bootArgs -Bound
    $header = New-Object byte[] $script:CrdBlock
    [Text.Encoding]::ASCII.GetBytes('CRDLOG01').CopyTo($header, 0)
    $Identity.CopyTo($header, 8)
    $fields = @($script:CrdLogBlocks, $DiskSectors, $Root.Lba, $Root.Sectors, $Log.Lba)
    for ($i = 0; $i -lt $fields.Count; $i++) {
        [BitConverter]::GetBytes([uint32]$fields[$i]).CopyTo($header, 24 + $i * 4)
    }
    return [pscustomobject]@{ Args = $bootArgs; Header = $header; Id = $id }
}

function Confirm-CrdTarget($Target, [string]$Esp, [string]$Data) {
    if ((Get-CrdTarget $Esp $Data).Token -cne $Target.Token) {
        throw 'USB identity or partition layout changed. Preview the selected device again.'
    }
}

function Publish-CrdEsp($Target, $Package, [string]$NewArgs, [string]$Esp, [string]$Data) {
    $root = $Target.Esp.Path
    Confirm-CrdTarget $Target $Esp $Data
    Assert-CrdEmpty $root
    $stageName = '.crd-usb-prepare-' + [guid]::NewGuid().ToString('N')
    $stage = [IO.Path]::Combine($root, $stageName)
    foreach ($name in $script:CrdEspFiles) {
        $record = $Package.Files[$name]
        $dest = [IO.Path]::Combine($stage, $name.Replace('/', '\'))
        $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dest))
        $expected = $record.Hash
        $file = [IO.File]::Open($dest, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        try {
            if ($name -ceq 'UniXNU/unixnu.toml' -and $NewArgs) {
                $menu = $Package.Menu.Replace(('args = "' + $Package.Args + '"'), ('args = "' + $NewArgs + '"'))
                $bytes = [Text.Encoding]::UTF8.GetBytes($menu)
                $expected = Get-CrdByteHash $bytes $bytes.Length
                $file.Write($bytes, 0, $bytes.Length)
            } else {
                $source = [IO.File]::OpenRead($record.Path)
                try { $source.CopyTo($file) }
                finally { $source.Dispose() }
            }
            $file.Flush($true)
        } finally { $file.Dispose() }
        $verify = [IO.File]::OpenRead($dest)
        try {
            if ((Get-FileHash -InputStream $verify -Algorithm SHA256).Hash -ine $expected) {
                throw "ESP readback mismatch: $name"
            }
        } finally { $verify.Dispose() }
    }
    Confirm-CrdTarget $Target $Esp $Data
    Assert-CrdEmpty $root @($stageName)
    [IO.Directory]::Move($stage, [IO.Path]::Combine($root, 'EFI'))
}

function Invoke-CrdUsbPreparation {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    if (!$EspLetter -or $EspLetter -eq $DataLetter -or ($Apply -and !$TargetToken) -or (!$Apply -and $TargetToken)) {
        throw 'Specify -EspLetter and optionally -DataLetter. Apply requires the preview -TargetToken.'
    }
    $package = Read-CrdBundle $Bundle
    $target = Get-CrdTarget $EspLetter $DataLetter
    if ($Apply -and $TargetToken -cne $target.Token) { throw 'Target token differs from the preview.' }
    Assert-CrdEmpty $target.Esp.Path
    $needed = ($package.Files.Values | Measure-Object -Property Size -Sum).Sum
    if ($target.Esp.SizeRemaining -lt ($needed + 1MB)) { throw 'Insufficient free space on the FAT32 USB partition.' }
    $serial = ([string]$target.Disk.SerialNumber).Trim()
    if ($serial.Length -gt 4) { $serial = $serial.Substring($serial.Length - 4) }
    Write-Output "USB disk $($target.Disk.Number): $($target.Disk.FriendlyName), serial suffix $serial, $($target.Disk.Size) bytes"
    Write-Output "FAT32 ${EspLetter}: $($target.Esp.Path) ($($target.Esp.Size) bytes)"
    Write-Output "Bundle source: $($package.Commit)"
    $newArgs = $null
    $raw = $null
    $image = $null
    $log = $null
    try {
        if ($DataLetter) {
            Write-Output "exFAT ${DataLetter}: $($target.Data.Path) ($($target.Data.Size) bytes)"
            Assert-CrdEmpty $target.Data.Path @('root-windows.img', 'root-windows.json')
            $logBytes = $script:CrdLogBlocks * $script:CrdBlock
            if ($target.Data.SizeRemaining -lt ($logBytes + $target.Data.AllocationUnitSize)) {
                throw 'Insufficient free space for the kernel boot log.'
            }
            $rootPath = [IO.Path]::Combine($target.Data.Path, 'root-windows.img')
            $unsafe = [IO.FileAttributes]'Directory, ReparsePoint, SparseFile, Compressed, Encrypted, Offline'
            if ([IO.File]::GetAttributes($rootPath) -band $unsafe) { throw 'Use a regular, fully allocated root-windows.img.' }
            Initialize-CrdNative
            Confirm-CrdTarget $target $EspLetter $DataLetter
            $image = [IO.File]::OpenRead($rootPath)
            $raw = [CrdUsb.ReadOnlyMedia]::OpenDisk($target.Disk.Number, $target.Disk.Size)
            Confirm-CrdTarget $target $EspLetter $DataLetter
            $partition = $target.DataPart
            $boot = [CrdUsb.ReadOnlyMedia]::ReadAt($raw, $partition.Offset, 512)
            $geometry = Read-CrdExfat $boot $partition.Offset $partition.Size $target.Data.AllocationUnitSize
            $rootRange = Get-CrdRange $geometry ([CrdUsb.ReadOnlyMedia]::GetExtent($image)) $image.Length
            $header = [CrdUsb.ReadOnlyMedia]::ReadAt($image, 0, 4096)
            $windows = @(Read-CrdRoot $header $image.Length)
            if ((ConvertTo-CrdHex $header) -cne
                (ConvertTo-CrdHex ([CrdUsb.ReadOnlyMedia]::ReadAt($raw, $rootRange.Offset, 4096)))) {
                throw 'The exFAT extent does not resolve to the root image on the selected USB.'
            }
            Write-Output "Root image LBA $($rootRange.Lba), $($rootRange.Sectors) sectors."
            if ($Apply) {
                foreach ($window in $windows) {
                    if ([CrdUsb.ReadOnlyMedia]::HashAt($raw, ($rootRange.Offset + $window.Offset), $window.Size) -cne $window.Hash) {
                        throw "Physical root window digest mismatch: $($window.Name)"
                    }
                    Write-Output "Verified physical root window $($window.Name)."
                }
                Confirm-CrdTarget $target $EspLetter $DataLetter
                Assert-CrdEmpty $target.Data.Path @('root-windows.img', 'root-windows.json')
                $logPath = [IO.Path]::Combine($target.Data.Path, 'kernel-boot-log.bin')
                $log = [IO.File]::Open($logPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::ReadWrite, [IO.FileShare]::Read)
                $initial = New-Object byte[] $logBytes
                $log.Write($initial, 0, $initial.Length)
                $log.Flush($true)
                $logRange = Get-CrdRange $geometry ([CrdUsb.ReadOnlyMedia]::GetExtent($log)) $log.Length
                $binding = New-CrdLogBinding $package.Args ($target.Disk.Size / 512) $rootRange $logRange ([guid]::NewGuid().ToByteArray())
                $newArgs = $binding.Args
                $log.Position = 0
                $log.Write($binding.Header, 0, $script:CrdBlock)
                $log.Flush($true)
                $binding.Header.CopyTo($initial, 0)
                $expected = Get-CrdByteHash $initial $initial.Length
                if ([CrdUsb.ReadOnlyMedia]::HashAt($log, 0, $logBytes) -cne $expected -or
                    [CrdUsb.ReadOnlyMedia]::HashAt($raw, $logRange.Offset, $logBytes) -cne $expected) {
                    throw 'Log container readback mismatch.'
                }
                Write-Output "Verified CRDLOG01 at LBA $($logRange.Lba), log ID $($binding.Id)."
            } else {
                Write-Output 'Apply will verify the three physical root window digests and allocate the log.'
            }
        }
        if (!$Apply) {
            Write-Output "TargetToken: $($target.Token)"
            Write-Output 'Preview only. No files written to USB.'
            return
        }
        Publish-CrdEsp $target $package $newArgs $EspLetter $DataLetter
        Write-Output 'Published the verified ARM64 USB boot files. Hardware: NOT RUN.'
    } finally {
        if ($log) { $log.Dispose() }
        if ($image) { $image.Dispose() }
        if ($raw) { $raw.Dispose() }
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    Invoke-CrdUsbPreparation
}
