param(
    [string]$Log = (Join-Path $PSScriptRoot 'kernel-boot-log.bin'),
    [string]$OutputName
)

$ErrorActionPreference = 'Stop'

function Read-U32($Bytes, [int]$Offset) {
    [BitConverter]::ToUInt32($Bytes, $Offset)
}
function Read-U64($Bytes, [int]$Offset) {
    [BitConverter]::ToUInt64($Bytes, $Offset)
}
function Get-Crc32([byte[]]$Bytes) {
    $table = New-Object 'UInt32[]' 256
    for ($i = 0; $i -lt 256; $i++) {
        $v = [uint32]$i
        for ($j = 0; $j -lt 8; $j++) {
            if (($v -band 1) -ne 0) { $v = ($v -shr 1) -bxor [uint32]3988292384 }
            else { $v = $v -shr 1 }
        }
        $table[$i] = $v
    }
    $crc = [uint32]::MaxValue
    foreach ($b in $Bytes) {
        $crc = ($crc -shr 8) -bxor $table[[int](($crc -bxor $b) -band 255)]
    }
    $crc -bxor [uint32]::MaxValue
}

try {
    if (-not [BitConverter]::IsLittleEndian) { throw 'Little endian host required' }
    $path = [IO.Path]::GetFullPath($Log)
    if ($path -notmatch '^[A-Za-z]:\\' -or $path.Substring(2).Contains(':') -or
        $path.Substring(3) -match '(^|\\)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|\\|$)') {
        throw 'Expected a local ordinary file path'
    }
    $item = Get-Item -LiteralPath $path -Force
    if ($item -isnot [IO.FileInfo] -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Expected an ordinary file'
    }
    for ($dir = $item.Directory; $null -ne $dir; $dir = $dir.Parent) {
        if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Reparse paths are unsupported' }
    }
    $block = 4096
    $capacity = 2097152
    $slot = $block + $capacity
    if ($item.Length -ne ($block + 2 * $slot)) { throw 'Invalid container length' }
    $raw = [IO.File]::ReadAllBytes($path)
    $ascii = [Text.Encoding]::ASCII
    if ($ascii.GetString($raw, 0, 8) -cne 'CRDLOG01' -or (Read-U32 $raw 24) -ne 1027) {
        throw 'Invalid Crd USB log container'
    }
    $best = $null
    foreach ($offset in @($block, ($block + $slot))) {
        if ($ascii.GetString($raw, $offset, 8) -cne 'CRDSNP01') { continue }
        $seq = Read-U64 $raw ($offset + 8)
        $total = Read-U64 $raw ($offset + 16)
        $size = Read-U32 $raw ($offset + 24)
        $expected = Read-U32 $raw ($offset + 28)
        $panic = Read-U32 $raw ($offset + 32)
        $reserved = Read-U32 $raw ($offset + 36)
        $wanted = if ($total -gt $capacity) { $capacity } else { $total }
        if ($seq -eq 0 -or $size -eq 0 -or $size -ne $wanted -or $panic -gt 1 -or $reserved -ne 0) { continue }
        $payload = New-Object 'Byte[]' ([int]$size)
        [Array]::Copy($raw, ($offset + $block), $payload, 0, [int]$size)
        if ((Get-Crc32 $payload) -ne $expected) { continue }
        if ($null -eq $best -or $seq -gt $best.Seq) {
            $best = @{ Seq = $seq; Total = $total; Panic = $panic; Payload = $payload }
        }
    }
    if ($null -eq $best) { throw 'No committed XNU logs in this container' }
    $stream = New-Object IO.MemoryStream
    try {
        $payload = $best.Payload
        if ($best.Total -gt $payload.Length) {
            $middle = $capacity / 2
            $stream.Write($payload, 0, $middle)
            $marker = $ascii.GetBytes("`n[$([decimal]$best.Total - [decimal]$payload.Length) bytes omitted]`n")
            $stream.Write($marker, 0, $marker.Length)
            $stream.Write($payload, $middle, $payload.Length - $middle)
        } else { $stream.Write($payload, 0, $payload.Length) }
        $clean = New-Object IO.MemoryStream
        try {
            foreach ($b in $stream.ToArray()) { if ($b -ne 0) { $clean.WriteByte($b) } }
            $bytes = $clean.ToArray()
        } finally { $clean.Dispose() }
    } finally { $stream.Dispose() }
    [Console]::Error.WriteLine("Snapshot $($best.Seq), panic=$($best.Panic)")
    if ($OutputName) {
        if ($OutputName -notmatch '^[A-Za-z0-9_-]+\.txt$' -or
            $OutputName -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])\.') { throw 'OutputName must be a simple .txt filename' }
        $dest = Join-Path $item.DirectoryName $OutputName
        $out = [IO.File]::Open($dest, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
        try { $out.Write($bytes, 0, $bytes.Length) } finally { $out.Dispose() }
    } else {
        $out = [Console]::OpenStandardOutput()
        $out.Write($bytes, 0, $bytes.Length)
        $out.Flush()
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
