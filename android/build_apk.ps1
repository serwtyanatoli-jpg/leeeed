$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# Sync shared web UI & default scenes into Android assets before building
New-Item -ItemType Directory -Force -Path "app\src\main\assets\web", "app\src\main\assets\shared" | Out-Null
Copy-Item "..\pc\web\*" "app\src\main\assets\web\" -Force
Copy-Item "..\shared\default_scenes.json" "app\src\main\assets\shared\" -Force

$sdk = if ($env:ANDROID_HOME) { $env:ANDROID_HOME } elseif ($env:ANDROID_SDK_ROOT) { $env:ANDROID_SDK_ROOT } else { "$env:LOCALAPPDATA\Android\Sdk" }
$env:ANDROID_HOME = $sdk
$env:ANDROID_SDK_ROOT = $sdk

$gradle = $null
if (Test-Path ".\gradlew.bat") {
    $gradle = ".\gradlew.bat"
} elseif (Get-Command gradle -ErrorAction SilentlyContinue) {
    $gradle = (Get-Command gradle).Source
} else {
    $found = Get-ChildItem -Path "$env:LOCALAPPDATA\Android\gradle" -Filter "gradle.bat" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { $gradle = $found.FullName }
}
if (-not $gradle) {
    throw "Gradle not found. Install Gradle 8+ or add gradle to PATH."
}

& $gradle assembleDebug --no-daemon
if ($LASTEXITCODE -ne 0) { throw "Gradle build failed with exit code $LASTEXITCODE" }

$apkOut = "app\build\outputs\apk\debug\app-debug.apk"
if (Test-Path $apkOut) {
    Copy-Item $apkOut "leeeed.apk" -Force
    Write-Host "`nBuilt Android APK: $PSScriptRoot\leeeed.apk" -ForegroundColor Green
} else {
    throw "APK not found at $apkOut"
}
