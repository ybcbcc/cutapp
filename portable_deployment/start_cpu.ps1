[CmdletBinding()]
param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8000,
    [string]$HostAddress = "127.0.0.1",
    [string]$PairingCode = "",
    [ValidateRange(1, 64)]
    [int]$CpuThreads = 2,
    [switch]$EnableVocalSeparation,
    [switch]$AllowModelDownload
)

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$StartScript = Join-Path $ProjectRoot "scripts\start.ps1"
if (-not (Test-Path -LiteralPath $StartScript -PathType Leaf)) {
    throw "The current start script is missing: $StartScript"
}

$StartParameters = @{
    HostAddress = $HostAddress
    Port = $Port
    CpuThreads = $CpuThreads
}
if ($PairingCode) {
    $StartParameters.PairingCode = $PairingCode
}
if ($EnableVocalSeparation) {
    $StartParameters.EnableVocalSeparation = $true
}
if (-not $AllowModelDownload) {
    $StartParameters.Offline = $true
}

& $StartScript @StartParameters
exit $LASTEXITCODE
