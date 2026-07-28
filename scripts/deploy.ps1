[CmdletBinding()]
param(
    [ValidateSet("auto", "cpu", "gpu")]
    [string]$Device = "auto",

    [switch]$Recreate,
    [switch]$NoPythonInstall,
    [switch]$NoFfmpegInstall,
    [switch]$SkipModels,
    [switch]$PlanOnly
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = "Stop"

$ProjectRoot = [System.IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$VenvDir = Join-Path $ProjectRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$RequirementsLock = Join-Path $ProjectRoot "requirements\requirements-runtime-lock.txt"
$ConstraintsFile = Join-Path $ProjectRoot "requirements\constraints.txt"
$EnvironmentExample = Join-Path $ProjectRoot ".env.example"
$EnvironmentFile = Join-Path $ProjectRoot ".env"
$ModelDownloader = Join-Path $ProjectRoot "scripts\download_models.py"
$MediaRoot = Join-Path $ProjectRoot "media"
$RuntimeDirectory = Join-Path $ProjectRoot ".runtime"
$RuntimeConfig = Join-Path $RuntimeDirectory "deployment.json"
$ReleaseApk = Join-Path $ProjectRoot "releases\CutPilot-lan-1.0.8.apk"
$ServedApk = Join-Path $ProjectRoot "src\web\static\mobile\cutpilot-controller-latest.apk"

$TorchVersion = "2.7.1"
$TorchVisionVersion = "0.22.1"
$TorchAudioVersion = "2.7.1"
$CpuTorchIndex = "https://download.pytorch.org/whl/cpu"
$GpuTorchIndex = "https://download.pytorch.org/whl/cu126"

function Write-Section {
    param([Parameter(Mandatory = $true)][string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Write-Notice {
    param([Parameter(Mandatory = $true)][string]$Message)
    Write-Host "    $Message"
}

function Write-WarningNotice {
    param([Parameter(Mandatory = $true)][string]$Message)
    Write-Host "WARNING: $Message" -ForegroundColor Yellow
}

function Assert-File {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Description
    )
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "$Description is missing: $Path"
    }
}

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$ArgumentList,
        [Parameter(Mandatory = $true)][string]$Description
    )

    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $FilePath @ArgumentList
        $nativeExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($nativeExitCode -ne 0) {
        throw "$Description failed with exit code $nativeExitCode."
    }
}

function Resolve-ExecutableFromPath {
    param([Parameter(Mandatory = $true)][string]$Name)

    $commands = @(Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue)
    foreach ($command in $commands) {
        if ($command.Source -and (Test-Path -LiteralPath $command.Source -PathType Leaf)) {
            return [System.IO.Path]::GetFullPath($command.Source)
        }
    }
    return $null
}

function Test-Python310Executable {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$PrefixArguments = @()
    )

    if (-not (Test-Path -LiteralPath $FilePath -PathType Leaf)) {
        return $null
    }
    if ($FilePath -match "\\Microsoft\\WindowsApps\\python(?:3)?\.exe$") {
        return $null
    }

    $probe = 'import platform,sys; print("{0}.{1}|{2}|{3}".format(sys.version_info[0],sys.version_info[1],platform.architecture()[0],sys.executable))'
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = @(& $FilePath @PrefixArguments -c $probe 2>$null)
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($exitCode -ne 0 -or $output.Count -eq 0) {
        return $null
    }

    $parts = ([string]$output[-1]).Trim().Split("|")
    if ($parts.Count -ne 3 -or $parts[0] -ne "3.10" -or $parts[1] -ne "64bit") {
        return $null
    }

    $resolved = $parts[2].Trim()
    if ($resolved -and (Test-Path -LiteralPath $resolved -PathType Leaf)) {
        return [System.IO.Path]::GetFullPath($resolved)
    }
    return $null
}

function Find-Python310 {
    $knownCandidates = @()
    if ($env:LOCALAPPDATA) {
        $knownCandidates += (Join-Path $env:LOCALAPPDATA "Programs\Python\Python310\python.exe")
    }
    if ($env:ProgramFiles) {
        $knownCandidates += (Join-Path $env:ProgramFiles "Python310\python.exe")
    }

    foreach ($candidate in $knownCandidates) {
        $resolved = Test-Python310Executable -FilePath $candidate
        if ($resolved) {
            return $resolved
        }
    }

    $launcher = Resolve-ExecutableFromPath -Name "py.exe"
    if ($launcher) {
        $resolved = Test-Python310Executable -FilePath $launcher -PrefixArguments @("-3.10")
        if ($resolved) {
            return $resolved
        }
    }

    $pythonCommands = @(Get-Command "python.exe" -CommandType Application -All -ErrorAction SilentlyContinue)
    foreach ($command in $pythonCommands) {
        $resolved = Test-Python310Executable -FilePath $command.Source
        if ($resolved) {
            return $resolved
        }
    }
    return $null
}

function Install-Python310 {
    $winget = Resolve-ExecutableFromPath -Name "winget.exe"
    if (-not $winget) {
        throw "Python 3.10 x64 was not found and winget is unavailable. Install CPython 3.10 x64, then run deploy.cmd again."
    }

    Write-Section "Installing Python 3.10 x64"
    Invoke-Checked -FilePath $winget -ArgumentList @(
        "install",
        "--id", "Python.Python.3.10",
        "--exact",
        "--scope", "user",
        "--accept-package-agreements",
        "--accept-source-agreements"
    ) -Description "Python installation"

    $python = Find-Python310
    if (-not $python) {
        throw "Python was installed but CPython 3.10 x64 could not be located. Open a new terminal and run deploy.cmd again."
    }
    return $python
}

function Get-NvidiaState {
    $nvidiaSmi = Resolve-ExecutableFromPath -Name "nvidia-smi.exe"
    if (-not $nvidiaSmi) {
        return [pscustomobject]@{
            Available = $false
            Command = $null
            Summary = "nvidia-smi was not found"
        }
    }

    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = @(& $nvidiaSmi "--query-gpu=name,driver_version" "--format=csv,noheader" 2>$null)
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($exitCode -ne 0 -or $output.Count -eq 0) {
        return [pscustomobject]@{
            Available = $false
            Command = $nvidiaSmi
            Summary = "nvidia-smi did not report a healthy NVIDIA GPU"
        }
    }

    return [pscustomobject]@{
        Available = $true
        Command = $nvidiaSmi
        Summary = (($output | ForEach-Object { ([string]$_).Trim() }) -join "; ")
    }
}

function Select-Device {
    param(
        [Parameter(Mandatory = $true)][string]$Requested,
        [Parameter(Mandatory = $true)]$NvidiaState
    )

    if ($Requested -eq "gpu") {
        if (-not $NvidiaState.Available) {
            throw "GPU deployment requires a working NVIDIA GPU and driver. $($NvidiaState.Summary). Use -Device cpu for Intel, AMD, or unsupported GPUs."
        }
        return "gpu"
    }
    if ($Requested -eq "cpu") {
        return "cpu"
    }
    if ($NvidiaState.Available) {
        return "gpu"
    }
    return "cpu"
}

function Resolve-ModelCache {
    $configured = $env:CUTAPP_MODEL_CACHE_DIR
    if ([string]::IsNullOrWhiteSpace($configured)) {
        $configured = $env:CUTPILOT_MODEL_CACHE_DIR
    }
    if ([string]::IsNullOrWhiteSpace($configured)) {
        return [System.IO.Path]::GetFullPath((Join-Path $ProjectRoot ".cache\models"))
    }
    if ([System.IO.Path]::IsPathRooted($configured)) {
        return [System.IO.Path]::GetFullPath($configured)
    }
    return [System.IO.Path]::GetFullPath((Join-Path $ProjectRoot $configured))
}

function Set-ModelCacheEnvironment {
    param([Parameter(Mandatory = $true)][string]$CacheDirectory)

    $huggingFaceHome = Join-Path $CacheDirectory "huggingface"
    $huggingFaceHub = Join-Path $huggingFaceHome "hub"
    $env:CUTAPP_MODEL_CACHE_DIR = $CacheDirectory
    $env:CUTPILOT_MODEL_CACHE_DIR = $CacheDirectory
    $env:HF_HOME = $huggingFaceHome
    $env:HF_HUB_CACHE = $huggingFaceHub
    $env:HUGGINGFACE_HUB_CACHE = $huggingFaceHub
    $env:TRANSFORMERS_CACHE = $huggingFaceHub
    $env:TORCH_HOME = Join-Path $CacheDirectory "demucs"
    $env:XDG_CACHE_HOME = $CacheDirectory
    $env:EASYOCR_MODULE_PATH = Join-Path $CacheDirectory "easyocr"
}

function Assert-SafeVenvPath {
    $expected = [System.IO.Path]::GetFullPath((Join-Path $ProjectRoot ".venv")).TrimEnd("\")
    $actual = [System.IO.Path]::GetFullPath($VenvDir).TrimEnd("\")
    if (-not [string]::Equals($expected, $actual, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to remove an unexpected virtual environment path: $actual"
    }
    if (-not $actual.StartsWith($ProjectRoot.TrimEnd("\") + "\", [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to remove a virtual environment outside the project."
    }
}

function Get-TorchState {
    param([Parameter(Mandatory = $true)][string]$Python)

    $probe = 'import importlib.metadata as m,json,torch; print(json.dumps({"torch":torch.__version__,"torchvision":m.version("torchvision"),"torchaudio":m.version("torchaudio"),"cuda":torch.version.cuda or ""}))'
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = @(& $Python -c $probe 2>$null)
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($exitCode -ne 0 -or $output.Count -eq 0) {
        return $null
    }
    try {
        return (([string]$output[-1]).Trim() | ConvertFrom-Json)
    }
    catch {
        return $null
    }
}

function Test-TorchState {
    param(
        [AllowNull()]$State,
        [Parameter(Mandatory = $true)][string]$SelectedDevice
    )

    if (-not $State) {
        return $false
    }
    if (-not ([string]$State.torch).StartsWith($TorchVersion)) {
        return $false
    }
    if (-not ([string]$State.torchvision).StartsWith($TorchVisionVersion)) {
        return $false
    }
    if (-not ([string]$State.torchaudio).StartsWith($TorchAudioVersion)) {
        return $false
    }
    if ($SelectedDevice -eq "cpu") {
        return [string]::IsNullOrWhiteSpace([string]$State.cuda)
    }
    return ([string]$State.cuda).StartsWith("12.6")
}

function Install-PyTorch {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$SelectedDevice
    )

    $indexUrl = $CpuTorchIndex
    if ($SelectedDevice -eq "gpu") {
        $indexUrl = $GpuTorchIndex
    }

    $currentState = Get-TorchState -Python $Python
    $matches = Test-TorchState -State $currentState -SelectedDevice $SelectedDevice
    if ($matches) {
        Write-Notice "PyTorch $TorchVersion already matches the selected $SelectedDevice runtime."
        return
    }

    $arguments = @("-m", "pip", "install", "--index-url", $indexUrl)
    $arguments += "--force-reinstall"
    $arguments += @(
        "torch==$TorchVersion",
        "torchvision==$TorchVisionVersion",
        "torchaudio==$TorchAudioVersion"
    )

    Write-Section "Installing PyTorch $TorchVersion for $SelectedDevice"
    Write-Notice "Official wheel index: $indexUrl"
    Invoke-Checked -FilePath $Python -ArgumentList $arguments -Description "PyTorch installation"
}

function Find-WinGetMediaExecutable {
    param([Parameter(Mandatory = $true)][string]$Name)

    $roots = @()
    if ($env:LOCALAPPDATA) {
        $roots += (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages")
    }
    if ($env:ProgramFiles) {
        $roots += (Join-Path $env:ProgramFiles "WinGet\Packages")
    }

    foreach ($root in $roots) {
        if (-not (Test-Path -LiteralPath $root -PathType Container)) {
            continue
        }
        $matches = @(Get-ChildItem -LiteralPath $root -Filter "$Name.exe" -File -Recurse -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match "Gyan\.FFmpeg" })
        if ($matches.Count -gt 0) {
            return [System.IO.Path]::GetFullPath($matches[0].FullName)
        }
    }
    return $null
}

function Find-MediaExecutable {
    param([Parameter(Mandatory = $true)][string]$Name)

    $fromPath = Resolve-ExecutableFromPath -Name "$Name.exe"
    if ($fromPath) {
        return $fromPath
    }

    $fromWinGet = Find-WinGetMediaExecutable -Name $Name
    if ($fromWinGet) {
        return $fromWinGet
    }

    $known = @(
        (Join-Path $ProjectRoot "ffmpeg\bin\$Name.exe"),
        "C:\ffmpeg\bin\$Name.exe",
        "C:\ProgramData\chocolatey\bin\$Name.exe"
    )
    foreach ($candidate in $known) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            return [System.IO.Path]::GetFullPath($candidate)
        }
    }
    return $null
}

function Get-ImageIoFfmpeg {
    param([Parameter(Mandatory = $true)][string]$Python)

    $probe = 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())'
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = @(& $Python -c $probe 2>$null)
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($exitCode -eq 0 -and $output.Count -gt 0) {
        $candidate = ([string]$output[-1]).Trim()
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            return [System.IO.Path]::GetFullPath($candidate)
        }
    }
    return $null
}

function Install-Ffmpeg {
    $winget = Resolve-ExecutableFromPath -Name "winget.exe"
    if (-not $winget) {
        throw "ffprobe is required but winget is unavailable. Install the Gyan FFmpeg package and run deploy.cmd again."
    }

    Write-Section "Installing FFmpeg and ffprobe"
    Invoke-Checked -FilePath $winget -ArgumentList @(
        "install",
        "--id", "Gyan.FFmpeg",
        "--exact",
        "--accept-package-agreements",
        "--accept-source-agreements"
    ) -Description "FFmpeg installation"
}

function Assert-MediaExecutable {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Name
    )

    Invoke-Checked -FilePath $Path -ArgumentList @("-version") -Description "$Name validation"
}

function Resolve-MediaTools {
    param([Parameter(Mandatory = $true)][string]$Python)

    $ffmpeg = Find-MediaExecutable -Name "ffmpeg"
    $ffprobe = Find-MediaExecutable -Name "ffprobe"

    if (-not $ffmpeg) {
        $ffmpeg = Get-ImageIoFfmpeg -Python $Python
    }
    if ($ffmpeg -and -not $ffprobe) {
        $siblingProbe = Join-Path (Split-Path -Parent $ffmpeg) "ffprobe.exe"
        if (Test-Path -LiteralPath $siblingProbe -PathType Leaf) {
            $ffprobe = [System.IO.Path]::GetFullPath($siblingProbe)
        }
    }

    if (-not $ffmpeg -or -not $ffprobe) {
        if ($NoFfmpegInstall) {
            throw "FFmpeg and ffprobe are both required. Install them or rerun without -NoFfmpegInstall."
        }
        Install-Ffmpeg
        $ffmpeg = Find-MediaExecutable -Name "ffmpeg"
        $ffprobe = Find-MediaExecutable -Name "ffprobe"
        if (-not $ffmpeg) {
            $ffmpeg = Get-ImageIoFfmpeg -Python $Python
        }
    }

    if (-not $ffmpeg -or -not $ffprobe) {
        throw "FFmpeg installation completed, but ffmpeg.exe and ffprobe.exe could not both be located. Open a new terminal and run deploy.cmd again."
    }

    Assert-MediaExecutable -Path $ffmpeg -Name "ffmpeg"
    Assert-MediaExecutable -Path $ffprobe -Name "ffprobe"
    return [pscustomobject]@{
        Ffmpeg = [System.IO.Path]::GetFullPath($ffmpeg)
        Ffprobe = [System.IO.Path]::GetFullPath($ffprobe)
    }
}

function Sync-ReleaseApk {
    if (-not (Test-Path -LiteralPath $ReleaseApk -PathType Leaf)) {
        Write-WarningNotice "Safe LAN APK not found at $ReleaseApk. The web download link will be populated when that release file is added."
        return
    }

    $targetDirectory = Split-Path -Parent $ServedApk
    New-Item -ItemType Directory -Path $targetDirectory -Force | Out-Null
    Copy-Item -LiteralPath $ReleaseApk -Destination $ServedApk -Force
    $sourceHash = (Get-FileHash -LiteralPath $ReleaseApk -Algorithm SHA256).Hash
    $targetHash = (Get-FileHash -LiteralPath $ServedApk -Algorithm SHA256).Hash
    if ($sourceHash -ne $targetHash) {
        throw "APK synchronization failed hash verification."
    }
    Write-Notice "Synchronized safe LAN APK (SHA256 $sourceHash)."
}

function Write-DeploymentState {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$SelectedDevice,
        [Parameter(Mandatory = $true)][string]$ModelCache,
        [Parameter(Mandatory = $true)]$MediaTools
    )

    New-Item -ItemType Directory -Path $RuntimeDirectory -Force | Out-Null
    $state = [ordered]@{
        schema_version = 1
        installed_at_utc = (Get-Date).ToUniversalTime().ToString("o")
        project_root = $ProjectRoot
        python = [System.IO.Path]::GetFullPath($Python)
        device = $SelectedDevice
        torch_version = $TorchVersion
        torch_variant = $(if ($SelectedDevice -eq "gpu") { "cu126" } else { "cpu" })
        model_cache = $ModelCache
        media_root = [System.IO.Path]::GetFullPath($MediaRoot)
        ffmpeg = $MediaTools.Ffmpeg
        ffprobe = $MediaTools.Ffprobe
    }
    $temporary = Join-Path $RuntimeDirectory ("deployment.{0}.tmp" -f [System.Guid]::NewGuid().ToString("N"))
    $state | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $temporary -Encoding UTF8
    Move-Item -LiteralPath $temporary -Destination $RuntimeConfig -Force
}

if (-not [System.Environment]::Is64BitOperatingSystem) {
    throw "CutAPP requires 64-bit Windows."
}

$nvidiaState = Get-NvidiaState
$selectedDevice = Select-Device -Requested $Device -NvidiaState $nvidiaState
$modelCache = Resolve-ModelCache
$systemPython = Find-Python310

Write-Section "CutAPP deployment plan"
Write-Notice "Project: $ProjectRoot"
Write-Notice "Requested device: $Device"
Write-Notice "Selected device: $selectedDevice"
Write-Notice "NVIDIA detection: $($nvidiaState.Summary)"
Write-Notice "PyTorch: $TorchVersion / torchvision $TorchVisionVersion / torchaudio $TorchAudioVersion"
Write-Notice "PyTorch index: $(if ($selectedDevice -eq 'gpu') { $GpuTorchIndex } else { $CpuTorchIndex })"
Write-Notice "Python 3.10 x64: $(if ($systemPython) { $systemPython } else { 'not currently installed' })"
Write-Notice "Virtual environment: $VenvDir$(if ($Recreate) { ' (recreate requested)' } else { '' })"
Write-Notice "Runtime lock: $RequirementsLock"
Write-Notice "Model cache: $modelCache"
Write-Notice "Model preload: $(if ($SkipModels) { 'skipped' } else { 'full profile' })"
Write-Notice "Media library: $MediaRoot"
Write-Notice "Environment file: $(if (Test-Path -LiteralPath $EnvironmentFile) { 'keep existing .env' } else { 'copy .env.example to .env' })"
Write-Notice "APK source: $(if (Test-Path -LiteralPath $ReleaseApk) { $ReleaseApk } else { 'safe LAN APK not present yet' })"
Write-Notice "FFmpeg installation allowed: $(-not $NoFfmpegInstall)"

if ($PlanOnly) {
    Write-Host ""
    Write-Host "PlanOnly completed. No directories, environments, packages, models, or configuration files were created." -ForegroundColor Green
    exit 0
}

Assert-File -Path $RequirementsLock -Description "Runtime dependency lock"
Assert-File -Path $ConstraintsFile -Description "Dependency constraints"
Assert-File -Path $EnvironmentExample -Description "Environment template"
if (-not $SkipModels) {
    Assert-File -Path $ModelDownloader -Description "Model downloader"
}

if (-not $systemPython) {
    if ($NoPythonInstall) {
        throw "CPython 3.10 x64 is required but was not found. Install it or rerun without -NoPythonInstall."
    }
    $systemPython = Install-Python310
}

if ($Recreate -and (Test-Path -LiteralPath $VenvDir)) {
    Assert-SafeVenvPath
    Write-Section "Recreating the virtual environment"
    Remove-Item -LiteralPath $VenvDir -Recurse -Force
}

if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    Write-Section "Creating the Python virtual environment"
    Invoke-Checked -FilePath $systemPython -ArgumentList @("-m", "venv", $VenvDir) -Description "Virtual environment creation"
}

$validatedVenvPython = Test-Python310Executable -FilePath $VenvPython
if (-not $validatedVenvPython) {
    throw "The project virtual environment is not CPython 3.10 x64. Rerun deploy.cmd with -Recreate."
}
$VenvPython = $validatedVenvPython

Write-Section "Updating Python packaging tools"
Invoke-Checked -FilePath $VenvPython -ArgumentList @(
    "-m", "pip", "install", "--upgrade",
    "pip==26.1.2",
    "setuptools==78.1.0",
    "wheel==0.47.0"
) -Description "Packaging tool installation"

Install-PyTorch -Python $VenvPython -SelectedDevice $selectedDevice

Write-Section "Installing locked CutAPP dependencies"
Invoke-Checked -FilePath $VenvPython -ArgumentList @(
    "-m", "pip", "install",
    "--requirement", $RequirementsLock,
    "--constraint", $ConstraintsFile
) -Description "Runtime dependency installation"
Invoke-Checked -FilePath $VenvPython -ArgumentList @("-m", "pip", "check") -Description "Dependency consistency check"

Set-ModelCacheEnvironment -CacheDirectory $modelCache
New-Item -ItemType Directory -Path $modelCache -Force | Out-Null
New-Item -ItemType Directory -Path $MediaRoot -Force | Out-Null

if (-not (Test-Path -LiteralPath $EnvironmentFile -PathType Leaf)) {
    Copy-Item -LiteralPath $EnvironmentExample -Destination $EnvironmentFile
    Write-Notice "Created .env from .env.example. Existing .env files are never overwritten."
}
else {
    Write-Notice "Kept the existing .env file."
}

Sync-ReleaseApk

if ($SkipModels) {
    Write-WarningNotice "Model preload was skipped. Models will be downloaded on demand, or can be fetched later with scripts\download_models.py."
}
else {
    Write-Section "Downloading the full model profile"
    Invoke-Checked -FilePath $VenvPython -ArgumentList @(
        $ModelDownloader,
        "--cache-dir", $modelCache,
        "--profile", "full"
    ) -Description "Model download"
}

Write-Section "Validating FFmpeg and ffprobe"
$mediaTools = Resolve-MediaTools -Python $VenvPython
Write-Notice "ffmpeg: $($mediaTools.Ffmpeg)"
Write-Notice "ffprobe: $($mediaTools.Ffprobe)"

Write-Section "Verifying the installation"
$verifyScript = Join-Path $ProjectRoot "scripts\verify_install.py"
Assert-File -Path $verifyScript -Description "Installation verifier"
Invoke-Checked -FilePath $VenvPython -ArgumentList @(
    $verifyScript,
    "--project-root", $ProjectRoot,
    "--device", $selectedDevice,
    "--model-cache", $modelCache,
    "--ffmpeg", $mediaTools.Ffmpeg,
    "--ffprobe", $mediaTools.Ffprobe
) -Description "Installation verification"

Write-DeploymentState -Python $VenvPython -SelectedDevice $selectedDevice -ModelCache $modelCache -MediaTools $mediaTools

Write-Host ""
Write-Host "CutAPP deployment completed successfully." -ForegroundColor Green
Write-Host "Run start.cmd to launch it. Pairing information will be displayed in that window." -ForegroundColor Green
