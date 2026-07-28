[CmdletBinding()]
param(
    [ValidateSet('Lan', 'Remote')]
    [string]$Flavor = 'Lan',
    [switch]$Offline
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = $PSScriptRoot
$Sdk = if ($env:ANDROID_HOME) {
    $env:ANDROID_HOME
} elseif ($env:ANDROID_SDK_ROOT) {
    $env:ANDROID_SDK_ROOT
} else {
    Join-Path $env:LOCALAPPDATA 'Android\Sdk'
}
if (-not (Test-Path -LiteralPath $Sdk)) {
    throw '未找到 Android SDK。请先在 Android Studio 中安装 SDK 36。'
}

$JavaCommand = Get-Command 'java.exe' -ErrorAction SilentlyContinue
$JavaHome = if ($env:JAVA_HOME -and (Test-Path -LiteralPath $env:JAVA_HOME)) {
    $env:JAVA_HOME
} elseif ($JavaCommand) {
    Split-Path -Parent (Split-Path -Parent $JavaCommand.Source)
} elseif (Test-Path -LiteralPath 'C:\Program Files\Android\Android Studio\jbr') {
    'C:\Program Files\Android\Android Studio\jbr'
} else {
    throw '未找到 JDK 17+。请安装 Android Studio，或设置 JAVA_HOME。'
}

$env:ANDROID_HOME = $Sdk
$env:ANDROID_SDK_ROOT = $Sdk
$env:JAVA_HOME = $JavaHome
$env:PATH = (Join-Path $JavaHome 'bin') + [IO.Path]::PathSeparator + $env:PATH

$GradleWrapper = Join-Path $ProjectRoot 'gradlew.bat'
$UserProfile = [Environment]::GetFolderPath([Environment+SpecialFolder]::UserProfile)
$GradleDistRoot = Join-Path $UserProfile '.gradle\wrapper\dists'
$CachedGradle = Get-ChildItem -LiteralPath $GradleDistRoot -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -like 'gradle-8.14.3-*' } |
    ForEach-Object { Get-ChildItem -LiteralPath $_.FullName -Filter 'gradle.bat' -File -Recurse -ErrorAction SilentlyContinue } |
    Select-Object -First 1
$Gradle = if ($CachedGradle) { $CachedGradle.FullName } else { $GradleWrapper }
if (-not (Test-Path -LiteralPath $Gradle)) {
    throw '缺少 Gradle Wrapper。请重新获取 android-app/gradle 目录。'
}

$Variant = $Flavor.Substring(0, 1).ToUpperInvariant() + $Flavor.Substring(1).ToLowerInvariant()
$Arguments = @(
    '--no-daemon',
    ":app:test${Variant}DebugUnitTest",
    ":app:assemble${Variant}Debug",
    ":app:lint${Variant}Debug"
)
if ($Offline) {
    $Arguments = @('--offline') + $Arguments
}
& $Gradle @Arguments
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$FlavorDirectory = $Flavor.ToLowerInvariant()
$Apk = Join-Path $ProjectRoot "app\build\outputs\apk\$FlavorDirectory\debug\app-$FlavorDirectory-debug.apk"
if (-not (Test-Path -LiteralPath $Apk)) {
    throw 'Gradle 完成，但没有找到 APK。'
}

$ApkSigner = Get-ChildItem -LiteralPath (Join-Path $Sdk 'build-tools') `
    -Filter 'apksigner.bat' -File -Recurse -ErrorAction SilentlyContinue |
    Sort-Object FullName -Descending |
    Select-Object -First 1
if ($ApkSigner) {
    & $ApkSigner.FullName verify --print-certs $Apk
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}
Write-Host "APK 已生成：$Apk"
