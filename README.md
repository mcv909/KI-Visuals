# KI-Visuals // Hailo-10H Constructivist & IBPV 4K60 AV-Engine

https://github.com/user-attachments/assets/a09ab59a-ce3a-4c91-bd69-469abd635a77

Deterministische 4K60-Audiovisual-Pipeline und Vollbild-Mediacenter für Minimal Techno, Acid und IDM auf dem **Raspberry Pi 5** mit **Raspberry Pi AI HAT+ 2 (Hailo-10H)**.

Das System verbindet eine **Offline-Audio-Dekonstruktion (inkl. 2,0 s Lookahead)** mit **NPU-gestützter Szenen-Choreografie** auf dem Hailo-10H und zwei umschaltbaren **4K60-GLSL-Engines**:
* **`(1) CONSTRUCT`** (`shaders/procrastinatus.glsl`): Konstruktivistische Demoszene-Geometrie mit Ping-Pong-Feedback und Track-DNA.
* **`(2) IBPV`** (`shaders/ibpv.glsl`): *Inspired By Plastikman Visuals* – diskrete 4K-LED-Matrix-Simulation mit Monolith-Spalten, symmetrischen Dual-Acid-Wellen, Rorschach-Zellen und Moiré-Käfigen in Acid-Grün, Amber, Eis-Cyan und Stroboskop-Weiß.

Beide Stile teilen sich denselben Audio- und NPU-Cache (`.npz` / `.choreo.npz`) und koexistieren ohne erneute Analyse nebeneinander (`4K:1`, `4K:2`, `4K:1+2`).

![AIM Constructivist Media Deck](docs/deck-preview.jpg)

---

## Features & Architektur

* **Flache Album-Ordner-Navigation (`[F]`):** Beliebige Alben- oder Set-Ordner unter `music/library/<Album>/` (bzw. `music/inbox/<Album>/`) für gezielte Ordner-Wiedergabe und ordnerweises Batch-Rendering.
* **4K60 Audio-Sync-Kalibrator (`[C]`):** Generiert ein frame-exaktes 90-BPM-Linien-Metronom (`3840x2160 @ 60 fps HEVC`) mit 1,6/3,2-kHz-Rim-Click + 65-Hz-Sub-Kick zur sekundenschnellen Lip-Sync-/AVR-Kalibrierung in `5 ms`-Schritten.
* **SSD-schonende Live-Telemetrie (`/dev/shm`):** Zeigt während laufender Hintergrund-Renders live STFT-Bänder, Hailo-10H-Logits, 6D-SVD-Koordinaten und GLSL-Uniforms im Mediacenter an – komplett über die Linux-RAM-Disk.
* **Kontingent- & Hitzeschutz:** Kontrollierte `+10`-Render-Batches (`[B]`), automatische Render-Pause während laufender TV-Wiedergabe (`SIGSTOP`) sowie thermische Kühlpause ab 78 °C SoC-Temperatur.

---

## Vorausgesetzte Hardware & Software

* **Raspberry Pi 5** (8 GB oder 16 GB empfohlen) mit aktivem Kühler und stabilem 27W-USB-C-Netzteil
* **Raspberry Pi AI HAT+ 2 (Hailo-10H)** auf PCIe Gen 3 (`hailo-h10-all`, `python3-h10-hailort >= 5.1`, `/usr/share/hailo-models/resnet_v1_50_h10.hef`)
* **Raspberry Pi OS / Debian 13 (Trixie, 64-bit, Wayland/`labwc`)**
* **4K-TV / Monitor** via HDMI; Audio über HDMI oder USB-DAC (Auto-Erkennung u. a. für Behringer UCA222 / TI PCM2902)

---

## Installation & Quickstart

```bash
git clone [https://github.com/mcv909/KI-Visuals.git](https://github.com/mcv909/KI-Visuals.git)
cd KI-Visuals

sudo apt update && sudo apt install -y \
  ffmpeg mpv wlopm bluez-obexd python3-tk python3-venv python3-pip \
  libegl1 libgles2 libgl1 libglfw3 libsndfile1

python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

# Hardware-Check (Hailo-10H + VideoCore VII 4K EGL)
python tools/smoketest.py

# 30s Test-Clip in Stil (2) IBPV rendern & abspielen
python src/renderer.py "trackname" --style 2 --res 1080p --start 60 --duration 30 --play

# Wohnzimmer-Autostart (systemd User-Services) & 5 Desktop-Icons einrichten
python tools/install_autostart.py
```

---

## Tastatursteuerung im `AIM // DECK`

| Taste | Funktion im Mediacenter | Funktion im laufenden 4K-Video (`mpv`) |
|---|---|---|
| `↑` / `↓` (`k` / `j`) | Durch Ordner oder Track-Karussell navigieren | Lautstärke `+5 %` / `-5 %` |
| `ENTER` | Ordner öffnen bzw. Track im gewählten Stil starten | Nächster Track im aktuellen Ordner |
| `F` / `Backspace` | Flache Album-Ordner-Auswahl öffnen / schließen | Sofort zurück zur Track-Auswahl |
| `M` | Visual-Stil umschalten: `(1) CONSTRUCT` ↔ `(2) IBPV` | Mute umschalten |
| `C` | **4K60 Audio-Sync-Kalibrator** starten | — |
| `ESC` | Filter schließen / Audio stoppen | Video/Kalibrator beenden & Sync speichern |
| `+` / `-` | Audio-Delay in `5 ms`-Schritten anpassen | Audio-Delay live um `±5 ms` justieren |
| `9` / `0` | Lautstärke `-5 %` / `+5 %` | Lautstärke `-5 %` / `+5 %` |
| `B` / `Shift+B` | `+10 Tracks` im aktiven Stil & Ordner rendern / Stopp | Zurück zur Track-Auswahl |
| `1` | Markierten Track im aktiven Stil (`1` oder `2`) rendern | — |
| `A` / `V` | Nur Audio abspielen / Nur fertige Videos filtern | — |
| `O` / `S` / `L` | Audio-Ausgang wechseln / Shuffle / Loop | — |
| `U` / `/` | USB-Stick (inkl. Album-Ordnern) importieren / Suche | — |
| `Z` / `Q` | TV/HDMI sofort in Standby / Deck schließen (Desktop) | Zurück zur Track-Auswahl |

---

## Lizenz

Veröffentlicht unter der [MIT License](LICENSE) – Copyright (c) 2026 Marc C. Vietor.
