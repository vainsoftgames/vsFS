$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$source = Join-Path $root 'peer/dist/windows-amd64'
$binary = Join-Path $source 'vsfs-peer.dll'
$expected = Get-Content (Join-Path $source 'SHA256SUMS') | Where-Object { $_ -match '^[a-fA-F0-9]{64}\s+vsfs-peer\.dll$' }
if ((Get-FileHash -Algorithm SHA256 $binary).Hash -eq '7cbe893bd0490df7dd4a824fc062f9f80b0f9f526febd329da833026d89ba3d4') {
    throw 'Test-only peer DLL cannot be installed'
}
if (!$expected -or (Get-FileHash -Algorithm SHA256 $binary).Hash -ne ($expected -split '\s+')[0]) {
    throw 'Peer DLL does not match the supplied SHA256SUMS'
}
$dest = Join-Path $root 'target/bonjour/release'
if (!(Test-Path -LiteralPath $dest -PathType Container)) { throw 'Build the Windows backend first' }
Copy-Item -LiteralPath $binary -Destination $dest
Copy-Item -LiteralPath (Join-Path $source 'NOTICE.txt') -Destination $dest

