[CmdletBinding()]
param(
    [switch]$SkipSmokeTest,
    [switch]$SkipModels,
    [switch]$Recreate,
    [switch]$PlanOnly
)

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$DeployScript = Join-Path $ProjectRoot "scripts\deploy.ps1"
if (-not (Test-Path -LiteralPath $DeployScript -PathType Leaf)) {
    throw "The current deployment script is missing: $DeployScript"
}
if ($SkipSmokeTest) {
    Write-Warning "-SkipSmokeTest is deprecated; the current deployment always runs verification."
}

$DeployParameters = @{ Device = "cpu" }
if ($SkipModels) {
    $DeployParameters.SkipModels = $true
}
if ($Recreate) {
    $DeployParameters.Recreate = $true
}
if ($PlanOnly) {
    $DeployParameters.PlanOnly = $true
}

& $DeployScript @DeployParameters
exit $LASTEXITCODE
