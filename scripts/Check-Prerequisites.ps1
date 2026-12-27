$ErrorActionPreference = 'Stop'
$tools = @{}
foreach ($name in @('rustc', 'cargo', 'ollama')) {
    $command = Get-Command $name -ErrorAction SilentlyContinue
    $tools[$name] = if ($command) { $command.Source } else { $null }
    if (-not $tools[$name] -and $name -in @('rustc', 'cargo')) {
        $candidate = Join-Path $env:USERPROFILE ".cargo\bin\$name.exe"
        if (Test-Path -LiteralPath $candidate) { $tools[$name] = $candidate }
    }
}
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = @()
if (Test-Path -LiteralPath $vswhere) {
    $vs = @(& $vswhere -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath)
}
$winfsp = Get-ItemProperty 'HKLM:\SOFTWARE\WOW6432Node\WinFsp' -ErrorAction SilentlyContinue
$root = if ($winfsp) { $winfsp.InstallDir } else { $null }
$ready = [bool]($tools.rustc -and $tools.cargo -and $vs.Count -and $root)
[ordered]@{
    observedUtc = [DateTime]::UtcNow.ToString('o')
    process64Bit = [Environment]::Is64BitProcess
    tools = $tools
    visualStudioCpp = $vs
    winfspInstallDirectory = $root
    prerequisitesDetected = $ready
    note = 'Detection only: driver loading, SDK compilation, mounting and filesystem semantics remain untested.'
} | ConvertTo-Json -Depth 4
if (-not $ready) { exit 1 }
