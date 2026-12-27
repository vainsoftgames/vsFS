# Build outside the live tree. Keep an independent backup of every replaced file.
param([switch]$Build)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$source = Join-Path $root 'peer/dist/windows-amd64-initiator'
$dest = Join-Path $root 'target/bonjour/release'
$stage = Join-Path $root 'target/initiator-stage'
$pin = (Get-Content -Raw (Join-Path $root 'crates/vsfs-fixture/initiator.sha256')).Trim()
$files = [ordered]@{'vsfs-peer.dll'=$pin; 'NOTICE.txt'='d6744a89d53a57c2c881f27f496cd62c5d712e4ca79e5cf8d862d6f4e46802bb'}
function Assert-PeerArtifact($path,$expected) {
    if ((Get-Item -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Unexpected link $path" }
    if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $expected) { throw "Unexpected SHA-256 for $path" }
}
foreach ($name in $files.Keys) { Assert-PeerArtifact (Join-Path $source $name) $files[$name] }
$engine = Join-Path $dest 'vsfs-library.exe'
if ($Build) {
    & cargo build --manifest-path (Join-Path $root 'Cargo.toml') --offline --locked --release --target-dir $stage --bin vsfs-library
    if ($LASTEXITCODE -ne 0) { throw 'Backend build failed' }
    $engine = Join-Path $stage 'release/vsfs-library.exe'
}
$files['vsfs-library.exe'] = (Get-FileHash -LiteralPath $engine).Hash
$backup = Join-Path $root ('.tools/peer-backup-' + [guid]::NewGuid().ToString('N'))
$prepared = Join-Path $backup 'prepared'
New-Item -ItemType Directory -Path $prepared -Force | Out-Null
New-Item -ItemType Directory -Path $dest -Force | Out-Null
Write-Output "Backup directory $backup"
foreach ($name in $files.Keys) {
    $from = if ($name -eq 'vsfs-library.exe') { $engine } else { Join-Path $source $name }
    $tmp = Join-Path $prepared $name
    [IO.File]::Copy($from,$tmp)
    Assert-PeerArtifact $tmp $files[$name]
}
function Test-PeerBackend($folder) {
    & (Join-Path $folder 'vsfs-library.exe') --check-peer
    if ($LASTEXITCODE -ne 0) { throw 'Restricted peer load failed. Rebuild with -Build.' }
}
Test-PeerBackend $prepared
$installed = @()
try {
    foreach ($name in $files.Keys) {
        $to = Join-Path $dest $name
        $tmp = Join-Path $prepared $name
        $old = Join-Path $backup $name
        if ([IO.File]::Exists($to)) {
            $hash = (Get-FileHash -LiteralPath $to).Hash
            Assert-PeerArtifact $to $hash
            if ($hash -eq $files[$name]) { continue }
            [IO.File]::Replace($tmp,$to,$old)
            $installed += $name
            Assert-PeerArtifact $old $hash
        } else {
            [IO.File]::Move($tmp,$to)
            $installed += $name
        }
        Assert-PeerArtifact $to $files[$name]
    }
    Test-PeerBackend $dest
} catch {
    [array]::Reverse($installed)
    foreach ($name in $installed) {
        $to = Join-Path $dest $name
        $old = Join-Path $backup $name
        $tmp = Join-Path $prepared $name
        if ([IO.File]::Exists($old)) { [IO.File]::Replace($old,$to,$tmp) }
        else { [IO.File]::Move($to,$tmp) }
    }
    throw
}
