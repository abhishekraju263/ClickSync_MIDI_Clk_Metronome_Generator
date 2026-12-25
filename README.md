# Click Sync

Click Sync is a low-latency Windows desktop live band click track synchronized to an external **Yamaha PSR-SX700** keyboard via USB MIDI.

## Features

- **24-PPQN MIDI Clock Sync (`0xF8`)** with `Start` (`0xFA`) and `Stop` (`0xFC`) transport tracking, Active Sensing (`0xFE`) filtering, and smooth adaptive tempo tracking.
- **Custom Meters & Beat Groupings:** Standard meters (`4/4`, `3/4`, `6/8`) and arbitrary odd/compound groupings (`7/8` as `2+2+3`, `3+2+2`, `2+3+2`, `5/8` as `2+3` or `3+2`).
- **Accents & Subdivisions:** Configurable main-beat accents and eighth/triplet/sixteenth subdivisions.
- **Pre-Rendered Audio Clicks:** `Woodblock`, `Classic Sine`, `Crisp Rim`, and `Digital Perc` synthesized in `float32` stereo with independent Accent / Main / Subdivision / Master levels and pitch shift.
- **WASAPI Audio Output:** Continuous PortAudio stream preferring **WASAPI Exclusive** with automatic **WASAPI Shared** fallback, sample-accurate scheduling, and live underrun/overrun diagnostics.
- **Timing Test Mode:** Built-in 24-PPQN MIDI Clock, Start, Stop, Tempo Ramp, and Jitter simulator for verification without physical hardware.
- **Modular Architecture:** Audio engine isolated behind `AudioEngineBase` and `MixerScheduler` for future migration to C++/JUCE.

## Quick Start

```powershell
cd D:\BandClick
.\.venv\Scripts\python.exe run_click_sync.py
```

## Running Automated Tests

```powershell
cd D:\BandClick
.\.venv\Scripts\python.exe -m pytest -v
```

## Packaging with PyInstaller

```powershell
cd D:\BandClick
.\.venv\Scripts\pyinstaller.exe clicksync.spec
```

The standalone Windows folder bundle will be created in `dist\ClickSync\ClickSync.exe`.

> **Latency Disclaimer:** Real-world round-trip / output latency depends on your laptop's audio codec, driver settings, buffer size, and USB MIDI interface. Always measure and verify timing using the Diagnostics panel and your Yamaha PSR-SX700 before live performance.
