$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../tools/Prepare-CrdUsb.ps1')

function Check([bool]$Condition, [string]$Message) {
    if (!$Condition) { throw "Test failed: $Message" }
}

function Reject([scriptblock]$Action, [string]$Message) {
    $rejected = $false
    try { $null = & $Action }
    catch { $rejected = $true }
    Check $rejected $Message
}

# These stubs fail if any test accidentally tries to discover real storage.
function Get-Partition { throw 'Device discovery forbidden in this test.' }
function Get-Disk { throw 'Device discovery forbidden in this test.' }
function Get-Volume { throw 'Device discovery forbidden in this test.' }

$argsLine = '-v serial=0 vc-text=1 window-auto=0 native-source-storage=1 crd-usb-root=1'
Assert-CrdBootArgs $argsLine
Reject { Assert-CrdBootArgs "$argsLine crd-usb-log-lba=3120" } 'reject prebound arguments'
Reject { Assert-CrdBootArgs "$argsLine crd-xhci=0x10000000" } 'reject firmware override'
Reject { Assert-CrdBootArgs "$argsLine vc-text=1" } 'reject repeated argument'
Reject { Assert-CrdBootArgs "$argsLine a=$('x' * 850)" } 'reserve runtime argument capacity'

$disk = [pscustomobject]@{
    Number = 3; BusType = 'USB'; FriendlyName = 'Fixture USB'; SerialNumber = 'Test-01'
    LogicalSectorSize = 512; Size = 64GB; PartitionStyle = 'GPT'
}
Assert-CrdDisk $disk
foreach ($bad in @(
    @{ Number = 0 }, @{ BusType = 'NVMe' }, @{ IsBoot = $true }, @{ IsSystem = $true },
    @{ IsReadOnly = $true }, @{ IsOffline = $true }, @{ FriendlyName = 'Think-Plus USB' },
    @{ LogicalSectorSize = 4096 }, @{ Size = 2TB }, @{ SerialNumber = '' }
)) {
    $changed = $disk.PSObject.Copy()
    foreach ($key in $bad.Keys) { $changed | Add-Member -Name $key -Value $bad[$key] -MemberType NoteProperty -Force }
    Reject { Assert-CrdDisk $changed } "reject disk variant $($bad | Out-String)"
}
$espPath = '\\?\Volume{11111111-2222-3333-4444-555555555555}\'
$part = [pscustomobject]@{
    DiskNumber = 3; DriveLetter = 'E'; GptType = $script:CrdEspType; MbrType = 0
    Offset = 1MB; Size = 1GB; AccessPaths = @($espPath)
}
$volume = [pscustomobject]@{
    Path = $espPath; DriveLetter = 'E'; FileSystem = 'FAT32'; FileSystemLabel = 'ESP'; AllocationUnitSize = 4096
}
Assert-CrdPartition $disk $part $volume E -Full
$part.GptType = $script:CrdBasicType
Assert-CrdPartition $disk $part $volume E
Reject { Assert-CrdPartition $disk $part $volume E -Full } 'full mode requires the GPT ESP type'
$disk.PartitionStyle = 'MBR'
foreach ($type in @(11, 12)) {
    $part.MbrType = $type
    Assert-CrdPartition $disk $part $volume E
}
$part.MbrType = 7
Reject { Assert-CrdPartition $disk $part $volume E } 'reject mismatched MBR type'
$disk.PartitionStyle = 'GPT'
$volume.FileSystem = 'exFAT'
Assert-CrdPartition $disk $part $volume E -Data
$volume.FileSystemLabel = 'Thinkplus'
Reject { Assert-CrdPartition $disk $part $volume E -Data } 'reject thinkplus volume label'

& {
    $windowsLetter = [IO.Path]::GetPathRoot([Environment]::SystemDirectory).Substring(0, 1)
    $selectedLetter = 'Q'
    if ($selectedLetter -eq $windowsLetter) { $selectedLetter = 'P' }
    $part.DriveLetter = $selectedLetter
    $part.GptType = $script:CrdEspType
    $part | Add-Member -MemberType NoteProperty -Name PartitionNumber -Value 1
    $volume.DriveLetter = $selectedLetter
    $volume.FileSystem = 'FAT32'
    $volume.FileSystemLabel = 'Dedicated USB'
    $other = [pscustomobject]@{
        DriveLetter = $windowsLetter; DiskNumber = 3; PartitionNumber = 2; GptType = $script:CrdMsrType
    }
    $partitionList = [Collections.Generic.List[object]]::new()
    $partitionList.Add($part)
    $calls = [Collections.Generic.List[string]]::new()
    function Get-Partition($DriveLetter, $DiskNumber) {
        if ($DiskNumber -eq 3) { $calls.Add('partition-list'); return $partitionList }
        if ($DriveLetter -eq $selectedLetter) { $calls.Add('selected-partition'); return $part }
        throw "Unexpected partition query: $DriveLetter $DiskNumber"
    }
    function Get-Disk($Number) {
        if ($Number -ne 3) { throw "Unexpected disk query: $Number" }
        $calls.Add('selected-disk')
        return $disk
    }
    function Get-Volume($DriveLetter) {
        if ($DriveLetter -ne $selectedLetter) { throw "Unexpected volume query: $DriveLetter" }
        $calls.Add('selected-volume')
        return $volume
    }
    Reject { Get-CrdTarget $windowsLetter '' } 'reject Windows letter before querying any partition'
    Check ($calls.Count -eq 0) 'no Windows partition query'
    $target = Get-CrdTarget $selectedLetter ''
    Check ($target.Token -cmatch '^[0-9a-f]{64}$' -and ($calls -join ',') -eq
        'selected-partition,selected-disk,selected-volume,partition-list') 'bind only the selected USB'
    $oldToken = $target.Token
    $disk.SerialNumber = 'Test-02'
    Check ((Get-CrdTarget $selectedLetter '').Token -cne $oldToken) 'replacement disk changes the token'
    $partitionList.Add($other)
    Reject { Get-CrdTarget $selectedLetter '' } 'reject Windows drive letter on the selected disk'
    Check ([IO.Path]::GetDirectoryName(($espPath + 'EFI\boot.efi')) -ceq ($espPath + 'EFI')) 'preserve GUID path syntax'
}

# Compile the native definitions and exercise only their in-memory functions.
Initialize-CrdNative
$stream = [IO.MemoryStream]::new([byte[]](0..127))
try {
    Check ((ConvertTo-CrdHex ([CrdUsb.ReadOnlyMedia]::ReadAt($stream, 8, 4))) -ceq '08090a0b') 'offset read'
    $expected = Get-CrdByteHash ([byte[]](8..11)) 4
    Check ([CrdUsb.ReadOnlyMedia]::HashAt($stream, 8, 4) -ceq $expected) 'bounded hash'
    Reject { [CrdUsb.ReadOnlyMedia]::ReadAt($stream, 126, 3) } 'reject short read'
} finally { $stream.Dispose() }

$boot = New-Object byte[] 512
[Text.Encoding]::ASCII.GetBytes('EXFAT   ').CopyTo($boot, 3)
[BitConverter]::GetBytes([uint64]2048).CopyTo($boot, 64)
[BitConverter]::GetBytes([uint64]65536).CopyTo($boot, 72)
[BitConverter]::GetBytes([uint32]24).CopyTo($boot, 80)
[BitConverter]::GetBytes([uint32]100).CopyTo($boot, 84)
[BitConverter]::GetBytes([uint32]128).CopyTo($boot, 88)
[BitConverter]::GetBytes([uint32]8000).CopyTo($boot, 92)
$boot[108] = 9
$boot[109] = 3
$boot[110] = 1
[BitConverter]::GetBytes([uint16]0xaa55).CopyTo($boot, 510)
$geometry = Read-CrdExfat $boot 1MB 32MB 4096
Check ($geometry.Base -eq 1114112) 'exFAT first LCN follows partition and heap offsets'
Reject { Read-CrdExfat $boot 2MB 32MB 4096 } 'reject incorrect exFAT partition base'
Reject { Read-CrdExfat $boot 1MB 16MB 4096 } 'reject volume outside selected partition'
Reject { Read-CrdExfat $boot 1MB 32MB 8192 } 'reject exFAT cluster size mismatch'
$root = Get-CrdRange $geometry @(4, 1024) 4MB
Check ($root.Lba -eq 2208 -and $root.Sectors -eq 8192) 'whole disk LBA mapping'
Reject { Get-CrdRange $geometry @(-1, 1024) 4MB } 'reject sparse cluster sentinel'
Reject { Get-CrdRange $geometry @(7999, 1024) 4MB } 'reject extent outside heap'
Reject { Get-CrdRange $geometry @(4, 512) 4MB } 'reject short extent'
$largeClusters = [pscustomobject]@{ Base = $geometry.Base; ClusterBytes = 64KB; Clusters = 8000 }
Check ((Get-CrdRange $largeClusters @(4, 65) (1027 * 4096)).Sectors -eq 8216) 'exclude partially used cluster tail'
$log = Get-CrdRange $geometry @(1032, 1027) (1027 * 4096)
$id = [byte[]](0..15)
$binding = New-CrdLogBinding $argsLine 67584 $root $log $id
$expectedHeader = '4352444c4f473031000102030405060708090a0b0c0d0e0f0304000000080100a008000000200000c0280000'
Check ((ConvertTo-CrdHex $binding.Header[0..43]) -ceq $expectedHeader) 'match Python media_binding header layout'
Check ($binding.Args -ceq "$argsLine crd-usb-root-lba=2208 crd-usb-root-sectors=8192 crd-usb-log-lba=10432 crd-usb-log-id=000102030405060708090a0b0c0d0e0f") 'match Python media_binding arguments'
Check (!($binding.Header[44..4095] -ne 0)) 'zero-fill remaining header'
Reject { New-CrdLogBinding $argsLine 67584 $root $log (New-Object byte[] 16) } 'reject zero log identity'
Reject { New-CrdLogBinding $argsLine 11000 $root $log $id } 'reject out-of-disk log'
$overlap = Get-CrdRange $geometry @(4, 1027) (1027 * 4096)
Reject { New-CrdLogBinding $argsLine 67584 $root $overlap $id } 'reject overlapping extents'

$header = New-Object byte[] 4096
[Text.Encoding]::ASCII.GetBytes('SHNGROOT').CopyTo($header, 0)
[BitConverter]::GetBytes([uint32]1).CopyTo($header, 8)
[BitConverter]::GetBytes([uint32]3).CopyTo($header, 12)
[BitConverter]::GetBytes([uint64]4MB).CopyTo($header, 16)
$entry = 24
$imageOffset = 1MB
foreach ($name in $script:CrdRootPins.Keys) {
    [Text.Encoding]::ASCII.GetBytes($name).CopyTo($header, $entry)
    [BitConverter]::GetBytes([uint64]$imageOffset).CopyTo($header, $entry + 32)
    [BitConverter]::GetBytes([uint64]512).CopyTo($header, $entry + 40)
    [BitConverter]::GetBytes([uint32]512).CopyTo($header, $entry + 48)
    [BitConverter]::GetBytes([uint32]1).CopyTo($header, $entry + 52)
    for ($i = 0; $i -lt 32; $i++) {
        $header[$entry + 56 + $i] = [Convert]::ToByte($script:CrdRootPins[$name].Substring($i * 2, 2), 16)
    }
    $entry += 128
    $imageOffset += 1MB
}
$sha = [Security.Cryptography.SHA256]::Create()
try {
    $sha.ComputeHash($header, 0, 4064).CopyTo($header, 4064)
    $windows = @(Read-CrdRoot $header 4MB)
    Check ($windows.Count -eq 3 -and $windows[2].Offset -eq 3MB) 'parse all three pinned windows'
    $header[28] = 1
    Reject { Read-CrdRoot $header 4MB } 'reject root header checksum mismatch'
    $header[28] = 0
    $header[80] = 0
    $sha.ComputeHash($header, 0, 4064).CopyTo($header, 4064)
    Reject { Read-CrdRoot $header 4MB } 'reject a rehashed header with an unpinned window'
} finally { $sha.Dispose() }

# Build an isolated local filesystem fixture. The digest substitution is test-only.
$testDir = Join-Path $PSScriptRoot ('.test-owner-' + [guid]::NewGuid().ToString('N'))
$bundleDir = Join-Path $testDir 'bundle'
$mockEsp = Join-Path $testDir 'esp'
$null = [IO.Directory]::CreateDirectory($mockEsp)
try {
    $sizes = [ordered]@{}
    $hashes = [ordered]@{}
    foreach ($name in $script:CrdEspFiles) {
        $relative = 'esp/EFI/' + $name
        $file = Join-Path $bundleDir $relative
        $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($file))
        $content = switch ($name) {
            'UniXNU/unixnu.toml' { 'args = "' + $argsLine + '"' }
            'UniXNU/acer-crd.tag' { 'CRDESP01' }
            default { 'fixture: ' + $name }
        }
        [IO.File]::WriteAllText($file, $content)
        $sizes[$relative] = [IO.FileInfo]::new($file).Length
        $hashes[$relative] = (Get-FileHash -LiteralPath $file).Hash.ToLowerInvariant()
    }
    $manifestPath = Join-Path $bundleDir 'manifest.json'
    $manifest = @{
        boot_args = $argsLine; boot_args_bytes = $argsLine.Length; usb_root_extent_required = $true
        ready_to_write = $false; source_commit = 'local'; files = $sizes; sha256 = $hashes
    }
    [IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 4))
    Reject { Read-CrdBundle $bundleDir } 'reject unknown trust cache even when manifest digest matches'
    $script:CrdTrustPin = $hashes['esp/EFI/UniXNU/Payloads/kernel.macho.trustcache']
    $package = Read-CrdBundle $bundleDir
    Check ($package.Files.Count -eq $script:CrdEspFiles.Count) 'load only expected ESP files'
    $target = [pscustomobject]@{ Esp = [pscustomobject]@{ Path = $mockEsp } }
    function Confirm-CrdTarget { }
    Publish-CrdEsp $target $package $binding.Args E U
    $menu = Join-Path $mockEsp 'EFI/UniXNU/unixnu.toml'
    Check ([IO.File]::ReadAllText($menu) -ceq ('args = "' + $binding.Args + '"')) 'publish bound menu'
    Reject { Publish-CrdEsp $target $package $null E '' } 'reject overwrite of preexisting EFI'
    Check ([IO.File]::ReadAllText($menu) -ceq ('args = "' + $binding.Args + '"')) 'existing menu preserved'
    $target.Esp.Path = Join-Path $testDir 'gop-esp'
    $null = [IO.Directory]::CreateDirectory($target.Esp.Path)
    Publish-CrdEsp $target $package $null E ''
    Check ([IO.File]::ReadAllText((Join-Path $target.Esp.Path 'EFI/UniXNU/unixnu.toml')) -ceq $package.Menu) 'preserve unbound GOP menu'
    [IO.File]::WriteAllText((Join-Path $bundleDir 'esp/EFI/BOOT/BOOTAA64.EFI'), 'corrupted')
    Reject { Read-CrdBundle $bundleDir } 'reject corruption of a packaged EFI file'
    Reject { Get-CrdBundleFile $bundleDir '../manifest.json' } 'reject manifest path traversal'
    Reject { Get-CrdBundleFile $bundleDir 'NUL.txt' } 'reject Windows device names in the manifest'
} finally {
    if ([IO.Path]::GetDirectoryName($testDir) -eq $PSScriptRoot -and
        [IO.Path]::GetFileName($testDir) -match '^\.test-owner-[a-f0-9]{32}$') {
        [IO.Directory]::Delete($testDir, $true)
    }
}

Write-Output 'Owner preparation checks passed without device access.'
