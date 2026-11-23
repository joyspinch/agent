[CmdletBinding()]
param(
    [ValidateSet('Plan', 'Archive', 'Verify', 'Restore')]
    [string]$Action = 'Plan',
    [string]$Name = 'research-001-005',
    [string]$Run,
    [string]$Output,
    [string]$SourceSnapshot,
    [switch]$Legacy,
    [switch]$Apply
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$Build = Join-Path $Root 'build'
$ArchiveRoot = Join-Path $Build 'archive'
$Reserved = @('current', 'evidence', 'archive', 'runs', 'README.md')
if ($Name -notmatch '^[a-zA-Z0-9][a-zA-Z0-9._-]*$') { throw 'Invalid archive name' }
$Archive = Join-Path $ArchiveRoot "$Name.zip"
$Catalog = Join-Path $ArchiveRoot "$Name.json"

function Assert-PlainPath([string]$Path) {
    $cursor = [IO.Path]::GetFullPath($Path)
    while ($cursor) {
        if (Test-Path -LiteralPath $cursor) {
            $item = Get-Item -LiteralPath $cursor -Force
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "Linked paths are not supported: $cursor"
            }
        }
        $cursor = [IO.Path]::GetDirectoryName($cursor)
    }
}

Assert-PlainPath $Build
Assert-PlainPath $ArchiveRoot

function Get-Digest([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-StreamDigest([IO.Stream]$Stream) {
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { return [Convert]::ToHexString($hasher.ComputeHash($Stream)).ToLowerInvariant() }
    finally { $hasher.Dispose() }
}

function Assert-RegularTree([IO.FileSystemInfo]$Item) {
    if ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Linked paths are not supported: $($Item.FullName)"
    }
    if ($Item.PSIsContainer) {
        foreach ($child in Get-ChildItem -LiteralPath $Item.FullName -Force) {
            Assert-RegularTree $child
        }
    }
}

function Get-Inputs {
    if ($Legacy) {
        return @(Get-ChildItem -LiteralPath $Build -Force | Where-Object Name -NotIn $Reserved)
    }
    if (-not $Run -or $Run -notmatch '^[a-zA-Z0-9][a-zA-Z0-9._-]*$') {
        throw 'Specify -Run <name> for a named directory in build/runs, or -Legacy for the old layout'
    }
    $path = Join-Path $Build "runs/$Run"
    Assert-PlainPath $path
    if (-not (Test-Path -LiteralPath $path -PathType Container)) { throw "Run not found: $path" }
    return @(Get-Item -LiteralPath $path)
}

function Get-Records([object[]]$Inputs) {
    $records = [Collections.Generic.List[object]]::new()
    foreach ($item in $Inputs) {
        Assert-RegularTree $item
        $files = if ($item.PSIsContainer) { @(Get-ChildItem -LiteralPath $item.FullName -File -Recurse -Force) } else { @($item) }
        foreach ($file in $files) {
            $relative = [IO.Path]::GetRelativePath($Build, $file.FullName).Replace('\', '/')
            $records.Add([pscustomobject]@{ Path = $file.FullName; Entry = "build/$relative"; Bytes = $file.Length })
        }
    }
    if ($SourceSnapshot) {
        Assert-PlainPath $SourceSnapshot
        $snapshot = Get-Item -LiteralPath $SourceSnapshot
        if (-not $snapshot.PSIsContainer) { throw 'Source snapshot must be a directory' }
        Assert-RegularTree $snapshot
        foreach ($file in Get-ChildItem -LiteralPath $snapshot.FullName -File -Recurse -Force) {
            $relative = [IO.Path]::GetRelativePath($snapshot.FullName, $file.FullName).Replace('\', '/')
            $records.Add([pscustomobject]@{ Path = $file.FullName; Entry = "source/$relative"; Bytes = $file.Length })
        }
    }
    return @($records | Sort-Object Entry)
}

function Get-Evidence([object[]]$Records) {
    $names = @('runner.json', 'config.json', 'results.json', 'diagnostics.json',
        'selftest-development.json', 'selftest-release.json', 'protocol-freeze.json',
        'cross-run-verification.json', 'results-summary.json', 'verify_delivery.py',
        'architecture.log', 'build-development.log', 'build-release.log',
        'selftest-development.log', 'selftest-release.log', 'experiment-release.log',
        'verify-release.log', 'verify-development.log', 'verify-reference.log',
        'analysis.log', 'verify-delivery-attempt-01.log', 'delivery-audit.log', 'delivery-audit-initial.log')
    $selected = @{}
    $eligible = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($record in $Records) {
        if (-not $record.Entry.StartsWith('build/')) { continue }
        $eligible.Add($record.Path) | Out-Null
        $relative = $record.Entry.Substring(6)
        $parts = $relative.Split('/')
        $isSummary = ($parts.Length -eq 2 -and $parts[1] -in $names) -or
            ($parts.Length -eq 3 -and $parts[0] -eq 'runs' -and $parts[2] -in $names) -or
            ($parts.Length -eq 4 -and $parts[0] -eq 'runs' -and $parts[2] -eq 'logs' -and $parts[3] -in $names)
        if ($isSummary -or $parts.Length -eq 1) {
            if ([IO.Path]::GetExtension($relative) -notin @('.exe', '.pyc', '.pyo')) {
                $selected[$record.Path] = $relative
            }
        }
    }
    # Preserve files explicitly linked by reports, even when they are not standard summaries.
    foreach ($document in @(Get-Item -LiteralPath (Join-Path $Root 'README.md')) + @(Get-ChildItem -LiteralPath (Join-Path $Root 'docs') -Filter '*.md')) {
        $text = [IO.File]::ReadAllText($document.FullName)
        foreach ($match in [regex]::Matches($text, '\[[^\]\r\n]*\]\(([^)\r\n]+)\)')) {
            $target = $match.Groups[1].Value.Trim('<', '>').Split('#')[0]
            if ($target -match '^[a-zA-Z]+:' -or $target.StartsWith('#')) { continue }
            $path = [IO.Path]::GetFullPath((Join-Path $document.DirectoryName $target))
            if ($eligible.Contains($path) -and [IO.File]::Exists($path)) {
                $selected[$path] = [IO.Path]::GetRelativePath($Build, $path)
            }
        }
    }
    return $selected
}

function Open-VerifiedArchive {
    Assert-PlainPath $Archive
    Assert-PlainPath $Catalog
    if (-not [IO.File]::Exists($Archive) -or -not [IO.File]::Exists($Catalog)) { throw 'Archive and catalog are required' }
    $index = Get-Content -LiteralPath $Catalog -Raw | ConvertFrom-Json
    if ((Get-Digest $Archive) -ne $index.sha256) { throw 'Archive checksum mismatch' }
    $zip = [IO.Compression.ZipFile]::OpenRead($Archive)
    try {
        $entry = $zip.GetEntry('_manifest.json')
        if (-not $entry) { throw 'Archive manifest is missing' }
        $reader = [IO.StreamReader]::new($entry.Open())
        try { $manifest = $reader.ReadToEnd() | ConvertFrom-Json }
        finally { $reader.Dispose() }
        if ($zip.Entries.Count -ne $manifest.files.Count + 1) { throw 'Archive file set differs from manifest' }
        $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
        foreach ($file in $manifest.files) {
            if (-not $seen.Add($file.entry)) { throw "Duplicate archive entry: $($file.entry)" }
            $data = $zip.GetEntry($file.entry)
            if (-not $data -or $data.Length -ne $file.bytes) { throw "Archive shape mismatch: $($file.entry)" }
            $stream = $data.Open()
            try { $digest = Get-StreamDigest $stream }
            finally { $stream.Dispose() }
            if ($digest -ne $file.sha256) { throw "Archive data mismatch: $($file.entry)" }
        }
        return [pscustomobject]@{ Zip = $zip; Manifest = $manifest; Catalog = $index }
    }
    catch { $zip.Dispose(); throw }
}

if ($Action -in @('Plan', 'Archive')) {
    $inputs = @(Get-Inputs)
    $records = @(Get-Records $inputs)
    $bytes = [long](($records | Measure-Object Bytes -Sum).Sum)
    Write-Output ("{0}: {1} files, {2:N2} MiB; destination {3}" -f $Action, $records.Count, ($bytes / 1MB), $Archive)
    if ($Action -eq 'Plan' -or -not $Apply) {
        $inputs | Select-Object Name, FullName | Format-Table -AutoSize
        Write-Output 'Preview only. Archive -Apply verifies every entry before removing expanded inputs.'
        exit 0
    }
    if ($records.Count -eq 0) { throw 'No files selected' }
    if ([IO.File]::Exists($Archive) -or [IO.File]::Exists($Catalog)) { throw 'Refusing to replace an existing archive' }
    foreach ($process in Get-Process) {
        $path = $null
        try { $path = $process.Path } catch { continue }
        if ($path -and $path.StartsWith($Build + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
            throw "Build executable is running: $path"
        }
    }
    [IO.Directory]::CreateDirectory($ArchiveRoot) | Out-Null
    $partial = "$Archive.partial"
    if ([IO.File]::Exists($partial)) { throw 'An incomplete archive exists; inspect it before retrying' }
    $manifestFiles = [Collections.Generic.List[object]]::new()
    $zip = [IO.Compression.ZipFile]::Open($partial, [IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($record in $records) {
            $digest = Get-Digest $record.Path
            $entry = $zip.CreateEntry($record.Entry, [IO.Compression.CompressionLevel]::Optimal)
            $inputStream = [IO.File]::OpenRead($record.Path)
            $outputStream = $entry.Open()
            try { $inputStream.CopyTo($outputStream) }
            finally { $inputStream.Dispose(); $outputStream.Dispose() }
            $manifestFiles.Add([pscustomobject]@{ entry = $record.Entry; bytes = $record.Bytes; sha256 = $digest })
        }
        $entry = $zip.CreateEntry('_manifest.json', [IO.Compression.CompressionLevel]::Optimal)
        $writer = [IO.StreamWriter]::new($entry.Open(), [Text.UTF8Encoding]::new($false))
        try { $writer.Write((@{ schemaVersion = 1; files = @($manifestFiles.ToArray()) } | ConvertTo-Json -Depth 5 -Compress)) }
        finally { $writer.Dispose() }
    }
    finally { $zip.Dispose() }
    [IO.File]::Move($partial, $Archive)
    $archiveBytes = (Get-Item -LiteralPath $Archive).Length
    $index = [ordered]@{ schemaVersion = 1; archive = [IO.Path]::GetFileName($Archive); sha256 = Get-Digest $Archive;
        createdUtc = [DateTime]::UtcNow.ToString('o'); files = $records.Count; originalBytes = $bytes;
        archiveBytes = $archiveBytes; sourceSnapshotIncluded = [bool]$SourceSnapshot;
        directories = @($inputs.Name); status = 'verification-pending'; expandedInputsRemoved = $false }
    $index | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $Catalog -Encoding utf8NoBOM
    $verified = Open-VerifiedArchive
    try {
        $byEntry = @{}
        foreach ($file in $verified.Manifest.files) { $byEntry[$file.entry] = $file }
        $currentRecords = @(Get-Records $inputs)
        if ($currentRecords.Count -ne $records.Count) { throw 'Input file set changed during archive' }
        foreach ($record in $currentRecords) {
            if (-not $byEntry.ContainsKey($record.Entry) -or
                (Get-Digest $record.Path) -ne $byEntry[$record.Entry].sha256) {
                throw "Input changed during archive: $($record.Path)"
            }
        }
    }
    finally { $verified.Zip.Dispose() }
    $evidence = Get-Evidence $records
    foreach ($path in $evidence.Keys) {
        $target = Join-Path $Build "evidence/$($evidence[$path])"
        Assert-PlainPath $target
        if (Test-Path -LiteralPath $target) { throw "Evidence target already exists: $target" }
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target)) | Out-Null
        [IO.File]::Copy($path, $target, $false)
        if ((Get-Digest $path) -ne (Get-Digest $target)) { throw "Evidence copy mismatch: $path" }
    }
    # Only the exact, verified inputs from this operation can be removed.
    foreach ($item in $inputs) { Remove-Item -LiteralPath $item.FullName -Recurse -Force }
    $index.status = 'verified'
    $index.expandedInputsRemoved = $true
    $index.evidenceFiles = $evidence.Count
    $index.verifiedUtc = [DateTime]::UtcNow.ToString('o')
    $index | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $Catalog -Encoding utf8NoBOM
    Write-Output ("PASS: {0} files verified; compressed to {1:N2} MiB; {2} readable evidence files retained" -f $records.Count, ($archiveBytes / 1MB), $evidence.Count)
    exit 0
}

$verified = Open-VerifiedArchive
try {
    if ($Action -eq 'Verify') {
        Write-Output "PASS: $($verified.Manifest.files.Count) archive files match their SHA256 and sizes"
        exit 0
    }
    if (-not $Run -or $Run -notmatch '^[a-zA-Z0-9][a-zA-Z0-9._-]*$') { throw 'Restore requires -Run <original-name>' }
    if (-not $Output) { throw 'Restore requires -Output build/runs/<name>' }
    $destination = [IO.Path]::GetFullPath((Join-Path $Root $Output))
    $runs = Join-Path $Build 'runs'
    if ([IO.Path]::GetDirectoryName($destination) -ne $runs -or [IO.Path]::GetFileName($destination) -notmatch '^[a-zA-Z0-9][a-zA-Z0-9._-]*$') {
        throw 'Restore destination must be one named directory directly inside build/runs'
    }
    Assert-PlainPath $destination
    if ([IO.Directory]::Exists($destination) -or [IO.File]::Exists($destination)) { throw 'Restore destination already exists' }
    $prefix = if ($Legacy) { "build/$Run/" } else { "build/runs/$Run/" }
    $selected = @($verified.Manifest.files | Where-Object { $_.entry.StartsWith($prefix, [StringComparison]::Ordinal) })
    if ($selected.Count -eq 0) { throw "Run not present in archive: $Run" }
    if (-not $Apply) { Write-Output "Preview: restore $($selected.Count) files to $destination; add -Apply to restore"; exit 0 }
    foreach ($file in $selected) {
        $relative = $file.entry.Substring($prefix.Length)
        $target = [IO.Path]::GetFullPath((Join-Path $destination $relative))
        if (-not $target.StartsWith($destination + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) { throw 'Unsafe archive path' }
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target)) | Out-Null
        $inputStream = $verified.Zip.GetEntry($file.entry).Open()
        $outputStream = [IO.File]::Open($target, [IO.FileMode]::CreateNew)
        try { $inputStream.CopyTo($outputStream) }
        finally { $inputStream.Dispose(); $outputStream.Dispose() }
        if ((Get-Digest $target) -ne $file.sha256) { throw "Restore checksum mismatch: $target" }
    }
    Write-Output "PASS: restored $($selected.Count) verified files to $destination"
}
finally { $verified.Zip.Dispose() }
