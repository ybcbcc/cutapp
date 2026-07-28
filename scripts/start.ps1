[CmdletBinding()]
param(
    [string]$HostAddress = "127.0.0.1",

    [ValidateRange(1, 65535)]
    [int]$Port = 8000,

    [string]$PairingCode,

    [ValidateRange(1, 64)]
    [int]$CpuThreads = 2,

    [switch]$EnableVocalSeparation,
    [switch]$Offline
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = "Stop"

$ProjectRoot = [System.IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$RuntimeConfig = Join-Path $ProjectRoot ".runtime\deployment.json"

if (-not (Test-Path -LiteralPath $RuntimeConfig -PathType Leaf)) {
    throw "CutAPP is not deployed yet. Run deploy.cmd first."
}

try {
    $deployment = Get-Content -LiteralPath $RuntimeConfig -Raw | ConvertFrom-Json
}
catch {
    throw "The deployment state is invalid. Run deploy.cmd again. $($_.Exception.Message)"
}

if ([int]$deployment.schema_version -ne 1) {
    throw "Unsupported deployment state version. Run deploy.cmd again."
}

$configuredRoot = [System.IO.Path]::GetFullPath([string]$deployment.project_root).TrimEnd("\")
$currentRoot = $ProjectRoot.TrimEnd("\")
if (-not [string]::Equals($configuredRoot, $currentRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "This project moved after deployment. Run deploy.cmd again from its current location."
}

$python = [System.IO.Path]::GetFullPath([string]$deployment.python)
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "The deployed Python environment is missing. Run deploy.cmd again."
}

function Resolve-ModelCache {
    $configured = $env:CUTAPP_MODEL_CACHE_DIR
    if ([string]::IsNullOrWhiteSpace($configured)) {
        $configured = $env:CUTPILOT_MODEL_CACHE_DIR
    }
    if ([string]::IsNullOrWhiteSpace($configured)) {
        $configured = [string]$deployment.model_cache
    }
    if ([string]::IsNullOrWhiteSpace($configured)) {
        $configured = Join-Path $ProjectRoot ".cache\models"
    }
    if ([System.IO.Path]::IsPathRooted($configured)) {
        return [System.IO.Path]::GetFullPath($configured)
    }
    return [System.IO.Path]::GetFullPath((Join-Path $ProjectRoot $configured))
}

function Add-DirectoryToPath {
    param([Parameter(Mandatory = $true)][string]$Directory)
    if (-not (Test-Path -LiteralPath $Directory -PathType Container)) {
        return
    }
    $pathParts = @($env:PATH -split ";" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    foreach ($part in $pathParts) {
        if ([string]::Equals($part.TrimEnd("\"), $Directory.TrimEnd("\"), [System.StringComparison]::OrdinalIgnoreCase)) {
            return
        }
    }
    $env:PATH = "$Directory;$env:PATH"
}

$modelCache = Resolve-ModelCache
$huggingFaceHome = Join-Path $modelCache "huggingface"
$huggingFaceHub = Join-Path $huggingFaceHome "hub"

$env:CUTAPP_MODEL_CACHE_DIR = $modelCache
$env:CUTPILOT_MODEL_CACHE_DIR = $modelCache
$env:HF_HOME = $huggingFaceHome
$env:HF_HUB_CACHE = $huggingFaceHub
$env:HUGGINGFACE_HUB_CACHE = $huggingFaceHub
$env:TRANSFORMERS_CACHE = $huggingFaceHub
$env:TORCH_HOME = Join-Path $modelCache "demucs"
$env:XDG_CACHE_HOME = $modelCache
$env:EASYOCR_MODULE_PATH = Join-Path $modelCache "easyocr"

if ($Offline) {
    $env:HF_HUB_OFFLINE = "1"
    $env:TRANSFORMERS_OFFLINE = "1"
}

$selectedDevice = ([string]$deployment.device).ToLowerInvariant()
if ($selectedDevice -eq "cpu") {
    $env:CUDA_VISIBLE_DEVICES = "-1"
    $env:DEMUCS_DEVICE = "cpu"
}
elseif ($selectedDevice -eq "gpu") {
    Remove-Item Env:\CUDA_VISIBLE_DEVICES -ErrorAction SilentlyContinue
    $env:DEMUCS_DEVICE = "cuda"
}
else {
    throw "The deployment state contains an invalid device. Run deploy.cmd again."
}

$env:OMP_NUM_THREADS = [string]$CpuThreads
$env:MKL_NUM_THREADS = [string]$CpuThreads
$env:OPENBLAS_NUM_THREADS = [string]$CpuThreads
$env:NUMEXPR_NUM_THREADS = [string]$CpuThreads

if ($EnableVocalSeparation) {
    $env:VOCAL_SEPARATION_ENABLED = "1"
}
else {
    $env:VOCAL_SEPARATION_ENABLED = "0"
}

$ffmpeg = [System.IO.Path]::GetFullPath([string]$deployment.ffmpeg)
$ffprobe = [System.IO.Path]::GetFullPath([string]$deployment.ffprobe)
if (-not (Test-Path -LiteralPath $ffmpeg -PathType Leaf)) {
    throw "The deployed ffmpeg executable is missing. Run deploy.cmd again."
}
if (-not (Test-Path -LiteralPath $ffprobe -PathType Leaf)) {
    throw "The deployed ffprobe executable is missing. Run deploy.cmd again."
}
Add-DirectoryToPath -Directory (Split-Path -Parent $ffmpeg)
Add-DirectoryToPath -Directory (Split-Path -Parent $ffprobe)
$env:IMAGEIO_FFMPEG_EXE = $ffmpeg

if ([string]::IsNullOrWhiteSpace($PairingCode)) {
    $PairingCode = [string](Get-Random -Minimum 100000 -Maximum 1000000)
}
$env:MOBILE_AUTH_ENABLED = "true"
$env:MOBILE_APP_TOKEN = $PairingCode

$env:PYTHONPATH = Join-Path $ProjectRoot "src"

Write-Host ""
Write-Host "CutAPP is starting..." -ForegroundColor Cyan
Write-Host "Local address: http://127.0.0.1:$Port"
if ($HostAddress -eq "0.0.0.0" -or $HostAddress -eq "::") {
    Write-Host "LAN address:   http://<this-computer-ip>:$Port"
}
else {
    Write-Host "Bind address:  http://$HostAddress`:$Port"
}
Write-Host "Pairing code: $PairingCode" -ForegroundColor Yellow
Write-Host "Runtime: $selectedDevice; model cache: $modelCache"
if ($Offline) {
    Write-Host "Offline model mode is enabled."
}
Write-Host "Press Ctrl+C to stop."
Write-Host ""

Push-Location $ProjectRoot
try {
    & $python -m uvicorn "app.main:app" --app-dir (Join-Path $ProjectRoot "src") --host $HostAddress --port $Port --workers 1
    $exitCode = $LASTEXITCODE
}
finally {
    Pop-Location
}

if ($exitCode -ne 0) {
    throw "CutAPP stopped with exit code $exitCode."
}
