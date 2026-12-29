<div align="center">

<picture>
  <img src="docs/assets/hero-banner.svg" alt="leeeed — Obsidian Pulse Studio" width="100%" />
</picture>

<br/>

**[🇷🇺 Русский](README.md)** &nbsp;·&nbsp; **🇬🇧 English**

<br/>

[![GitHub Release](https://img.shields.io/github/v/release/serwtyanatoli-jpg/leeeed?style=for-the-badge&color=ff1644&labelColor=0b0e16)](https://github.com/serwtyanatoli-jpg/leeeed/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/serwtyanatoli-jpg/leeeed/ci.yml?style=for-the-badge&label=CI&labelColor=0b0e16)](https://github.com/serwtyanatoli-jpg/leeeed/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-1c76ff?style=for-the-badge&labelColor=0b0e16)](LICENSE)
[![Platform](https://img.shields.io/badge/Windows%2010%2F11%20%2B%20Android-00e6ff?style=for-the-badge&labelColor=0b0e16)](https://github.com/serwtyanatoli-jpg/leeeed/releases)
[![Stars](https://img.shields.io/github/stars/serwtyanatoli-jpg/leeeed?style=for-the-badge&color=b01eff&labelColor=0b0e16)](https://github.com/serwtyanatoli-jpg/leeeed/stargazers)

<br/>

**Cross-platform Bluetooth LE LED Strip Studio crafted in Obsidian Pulse**

*50 FPS BLE · Zero-Freeze DXGI Ambilight · 12 Drum-Reactive Music Modes (Kick / Snare / 808 / Drop) · 41 Scenes + Timeline Editor · Yandex Alice & MQTT · 120 FPS Android UI*

<br/>

[Download `leeeed.exe` & `leeeed.apk`](https://github.com/serwtyanatoli-jpg/leeeed/releases/latest) &nbsp;·&nbsp; [Features](#features) &nbsp;·&nbsp; [Quick Start](#quick-start) &nbsp;·&nbsp; [BLE Protocols](shared/protocol.md) &nbsp;·&nbsp; [Changelog](CHANGELOG.md)

</div>

---

## Preview

<table>
  <tr>
    <td width="68%" valign="top">
      <img src="docs/assets/preview-studio.png" alt="leeeed Desktop Studio — Color Wheel & Quick Scenes" />
      <br/>
      <img src="docs/assets/preview-music.png" alt="leeeed Studio Music DSP — 12 Modes with Kick / Snare / Drop Detectors" />
    </td>
    <td width="32%" valign="top" align="center">
      <img src="docs/assets/preview-mobile.png" alt="leeeed Android App — Obsidian Pulse 120 FPS" />
      <sub><b>Android App</b> — Direct BLE + PC Wi-Fi Remote + Quick Tile & 4×1 Home Widget</sub>
    </td>
  </tr>
</table>

---

## Features

### 50–60 FPS BLE Engine & Multi-Controller Support
- **Smart Windows BLE (WinRT)**: automatic `public` / `random` address-type detection & fallback, non-connectable beacon filtering, one-click soft Bluetooth radio reset, infinite background **Watchdog**, and RSSI-adaptive FPS throttling.
- **Auto-Detected LED Strip Protocols**:
  - **ELK-BLEDOM / Lotus Lantern / MELK / duoCo StripX / XSL** (`fff0` / `fff3`, including encrypted `ELK-*` models)
  - **Triones / HappyLighting / LEDBlue / QHM / MagicHome BLE** (`ffd5` / `ffd9`, `ffe5` / `ffe9`)
  - **Govee** (`ihoment_H61xx` / `GBK_H61xx`, 20-byte XOR frames)
  - **BJ-LED / MohuanLED** (`ee01` / `ee02`)
  - Generic writable-characteristic fallback (`ffe0`, `ae30`, `ffb0`).
- **Studio Color Calibration**: Soft-Toe gamma for flicker-free low brightness, per-channel R/G/B gain balance, software & hardware RGB pin reordering (`RGB`, `GRB`, `BRG`, etc.), screen eyedropper, and OKLab smooth crossfades.

### Studio Music Sync (12 Modes + 10 Palettes)
- **Zero-Mic Digital Capture**: Windows **WASAPI Loopback** (speakers, headphones, USB DACs, and Bluetooth speakers with `0..250 ms` latency sync); Android system audio mix or microphone.
- **16-band equalizer** with adjustable gain and a solo preview on the strip. In 808 / Sub-Bass mode you can disable the kick flash.
- **Drum controls** for kick, snare, hi-hat, ride and crash. Vocal + Cymbals gives each cymbal its own color accent and decay. [Detection tests and limitations (Russian)](docs/CYMBALS_BENCHMARK.md).
- **Lighting modes**
  - **Kick Only** (`kick_only`) — crisp punch strictly on kick drums (35–118 Hz), ignoring vocals and hi-hats.
  - **Kick + Snare** (`kick_snare`) — dual-channel percussion (Bass color for kicks, High color for snares/claps).
  - **Bass Punch** (`bass_punch`) — atmospheric mid/high glow + punchy kick hits.
  - **808 / Sub-Bass** (`sub_808`) — deep sub-bass wave (24–92 Hz) tuned for phonk, trap, and DnB.
  - **Kick Sidechain** (`kick_invert`) — club ducking effect that dips on every kick and swells back up.
  - **Drop Rush** (`drop_rush`) — calm verses with an explosive color surge on drops.
  - Plus **Beat**, **Frequency**, **Vocal + Cymbals**, **Rave / Strobe**, **Spectrum**, and **Chill / Lo-Fi**.

### Zero-Freeze DXGI Ambilight (Windows)
- GPU-accelerated screen capture via `dxcam` (with automatic `mss` fallback) for zero FPS drops in games.
- Configurable capture zones (*Full Screen / Edges / Top / Bottom / Center*), 21:9 letterbox & taskbar rejection, and silky 50 FPS output interpolation.

### Scenes, Timeline Editor & Smart PC Automation
- **41 Built-in Scenes** + **Visual Timeline & Procedural Editor** (Catmull-Rom / OKLab flow, JSON import/export, live strip preview).
- **Living Modes**: 24h Circadian Rhythm, Sunrise Alarm, Sleep Timer, Light Pomodoro, Live Weather (Open-Meteo), PC Telemetry Pulse (GPU temp / CPU load), Keyboard & Mouse Reactive FX.
- **Smart PC**: visual notifications (Telegram, Discord, Steam, WhatsApp), per-app `.exe` lighting profiles, AFK idle dimming, and a **floating HUD mini-controller** over games (`Ctrl+Alt+Space`).

### Yandex Smart Home (Alice), Wi-Fi Remote & 120 FPS Android App
- **Yandex Smart Home v1.0 Skill Backend** (`/yandex`, OAuth2, `HEAD /v1.0`, `POST /v1.0/user/unlink`, RGB, brightness, Kelvin presets, 16 scenes + virtual mode buttons).
- **Built-in MQTT Client** (WQTT.RU / Mosquitto) for zero-tunnel smart home integration.
- **QR-Code Wi-Fi Remote**: control your PC strip, Ambilight, and music sync from any phone on your LAN.
- **120 FPS-Optimized Android App**: non-blocking async Wi-Fi proxy, GPU conic-gradient color wheel and `scaleY` spectrum, **Quick Settings Tile**, and **4×1 Home Screen Widget**.

---

## Quick Start

### Option 1: Prebuilt Releases (Recommended)
Download the latest binaries from [**GitHub Releases**](https://github.com/serwtyanatoli-jpg/leeeed/releases/latest):
- **`leeeed.exe`** — portable Windows 10/11 build (no Python required).
- **`leeeed.apk`** — Android 8.0+ app.

### Option 2: Run Windows App from Source

```powershell
git clone https://github.com/serwtyanatoli-jpg/leeeed.git
cd leeeed

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r pc\requirements.txt

python pc\run.py
```

#### Build Standalone `leeeed.exe`
```powershell
pip install pyinstaller
powershell -ExecutionPolicy Bypass -File pc\build_exe.ps1
# Output: pc\dist\leeeed.exe
```

### Option 3: Build Android App (`leeeed.apk`)
Requires Android SDK (`ANDROID_HOME`) and Gradle 8+ (or Android Studio):
```powershell
powershell -ExecutionPolicy Bypass -File android\build_apk.ps1
# Output: android\leeeed.apk
```

---

## Windows Global Hotkeys

| Shortcut | Action |
|---|---|
| `Ctrl + Alt + L` | Toggle strip power |
| `Ctrl + Alt + A` | Toggle DXGI Ambilight |
| `Ctrl + Alt + M` | Toggle Music Sync |
| `Ctrl + Alt + Space` | Toggle floating HUD mini-controller |
| `Ctrl + Alt + 1..5` | Launch pinned quick scenes |

---

## Project Structure

```text
leeeed/
├── pc/                     # Windows app (Python + PyWebView + Bleak)
│   ├── run.py              # Entry point (window, system tray, HUD overlay, logs)
│   ├── build_exe.ps1       # PyInstaller standalone EXE build script
│   ├── requirements.txt    # Python dependencies
│   ├── lumina/             # Core: BLE, protocols, Audio DSP, DXGI Ambilight, Alice, Smart PC
│   ├── web/                # Unified Web UI (Obsidian Pulse HTML/CSS/JS + launch splash)
│   └── tests/              # Unit & integration tests
├── android/                # Android app (Kotlin + BLE GATT + Quick Tile + Widget)
│   └── build_apk.ps1       # Web UI sync + APK build script
├── shared/                 # Shared resources between PC and Android
│   ├── default_scenes.json # 41 built-in scenes
│   └── protocol.md         # BLE LED protocol reference
└── docs/assets/            # Hero banner and UI screenshots
```

---

## Testing & Contributing

```powershell
python pc\tests\test_core.py
```

- BLE Protocol Specification: [shared/protocol.md](shared/protocol.md)
- Contributing Guide (adding new LED controllers or audio modes): [CONTRIBUTING.md](CONTRIBUTING.md)
- Changelog: [CHANGELOG.md](CHANGELOG.md)

## License

Released under the **MIT License** — see [LICENSE](LICENSE).
