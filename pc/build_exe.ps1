param([switch]$Sign)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
. .\release_key.ps1
$python = (Resolve-Path '..\.venv\Scripts\python.exe').Path
$version = & $python -c "from lumina import __version__; print(__version__)"
if ($LASTEXITCODE -ne 0) { throw "Cannot read leeeed version" }
if ($Sign) {
    $key = Open-ReleaseKey
    if ($key.ToXmlString($false) -ne (Get-Content .\release-public.xml -Raw).Trim()) {
        throw "The signing key does not match release-public.xml"
    }
}
New-Item -ItemType Directory -Force -Path .\build | Out-Null
& "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe /platform:x64 /optimize+ /out:build\Updater.exe /resource:release-public.xml,release.xml Updater.cs
if ($LASTEXITCODE -ne 0) { throw "Updater build failed" }

# Generate high-res supersampled Obsidian Pulse leeeed.ico
..\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, '.'); from pathlib import Path; from lumina.icon_art import generate_app_ico; p = generate_app_ico(Path('leeeed.ico')); print('Generated', p, p.stat().st_size, 'bytes')"

if ($LASTEXITCODE -ne 0) { throw "Icon generation failed" }
& $python -m PyInstaller `
  --noconfirm `
  --clean `
  --windowed `
  --onefile `
  --name "leeeed" `
  --icon "leeeed.ico" `
  --add-data "leeeed.ico;." `
  --add-data "build\Updater.exe;." `
  --add-data "web;web" `
  --add-data "..\shared\default_scenes.json;shared" `
  --collect-all "dxcam" `
  --hidden-import "comtypes" `
  --hidden-import "bleak.backends.winrt" `
  --hidden-import "bleak.backends.winrt.scanner" `
  --hidden-import "bleak.backends.winrt.client" `
  --hidden-import "winrt.windows.devices.bluetooth" `
  --hidden-import "winrt.windows.devices.bluetooth.genericattributeprofile" `
  --hidden-import "winrt.windows.devices.radios" `
  --collect-submodules "winrt.windows.devices.radios" `
  --hidden-import "winrt.windows.media.control" `
  --hidden-import "pyaudiowpatch" `
  --hidden-import "paho.mqtt.client" `
  --hidden-import "pystray._win32" `
  --hidden-import "pynput.keyboard._win32" `
  --hidden-import "pynput.mouse._win32" `
  run.py

if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }
$outputPath = Join-Path $PSScriptRoot 'dist\leeeed.exe'
if (Test-Path -LiteralPath "$outputPath.sig") { Remove-Item -LiteralPath "$outputPath.sig" }
if ($Sign) {
    try { Write-ReleaseSignature $key $version $outputPath }
    finally { $key.Dispose() }
    Write-Host "Release v$version signed: $outputPath.sig"
}
Write-Host "`nBuilt standalone EXE: $PSScriptRoot\dist\leeeed.exe" -ForegroundColor Green
