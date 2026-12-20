$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# Generate high-res supersampled Obsidian Pulse leeeed.ico
..\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, '.'); from pathlib import Path; from lumina.icon_art import generate_app_ico; p = generate_app_ico(Path('leeeed.ico')); print('Generated', p, p.stat().st_size, 'bytes')"

..\.venv\Scripts\pyinstaller.exe `
  --noconfirm `
  --clean `
  --windowed `
  --onefile `
  --name "leeeed" `
  --icon "leeeed.ico" `
  --add-data "leeeed.ico;." `
  --add-data "web;web" `
  --add-data "..\shared\default_scenes.json;shared" `
  --collect-all "dxcam" `
  --hidden-import "comtypes" `
  --hidden-import "bleak.backends.winrt" `
  --hidden-import "bleak.backends.winrt.scanner" `
  --hidden-import "bleak.backends.winrt.client" `
  --hidden-import "winrt.windows.devices.radios" `
  --collect-submodules "winrt.windows.devices.radios" `
  --hidden-import "pyaudiowpatch" `
  --hidden-import "paho.mqtt.client" `
  --hidden-import "pystray._win32" `
  --hidden-import "pynput.keyboard._win32" `
  --hidden-import "pynput.mouse._win32" `
  run.py

Write-Host "`nBuilt standalone EXE: $PSScriptRoot\dist\leeeed.exe" -ForegroundColor Green
