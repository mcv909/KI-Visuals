#!/usr/bin/env python3
"""4K-HEVC Vollbild-Jukebox für Schreibtisch & Wohnzimmer (inkl. Auto-UCA222 & Wayland Zero-Copy)."""
import argparse
import random
import subprocess
import sys
from pathlib import Path

RENDERS = Path(__file__).resolve().parent.parent / "renders"
USB_KEYWORDS = ("codec", "uca222", "uca202", "pcm2902", "burr-brown", "usb")


def detect_usb_audio_device() -> str | None:
    """Sucht in mpv nach einem angeschlossenen USB-DAC (z.B. Behringer UCA222 / TI PCM2902)."""
    proc = subprocess.run(
        ["mpv", "--audio-device=help"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    lines = proc.stdout.splitlines()
    # Bevorzuge PipeWire-Devices, danach ALSA
    for prefix in ("'pipewire/", "'alsa/"):
        for line in lines:
            stripped = line.strip()
            if stripped.startswith(prefix) and any(k in stripped.lower() for k in USB_KEYWORDS):
                # Kamera-Mikrofone ignorieren
                if "insta360" in stripped.lower():
                    continue
                return stripped.split("'")[1]
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="4K Hardware-HEVC Wohnzimmer-Player")
    parser.add_argument("query", nargs="?", default=None, help="Teilname des Videos (leer = ganze Playlist)")
    parser.add_argument("--list-audio", action="store_true", help="Alle Audio-Ausgänge auflisten")
    parser.add_argument(
        "--audio-device",
        default="auto",
        help="'auto' (nutzt UCA222 falls angesteckt, sonst Standard/HDMI) oder exakter mpv-Device-String",
    )
    parser.add_argument(
        "--audio-delay",
        type=float,
        default=0.0,
        help="Audio-Verzögerung in Sekunden zum Ausgleich von TV-Bildverarbeitung (z.B. 0.045)",
    )
    parser.add_argument("--shuffle", action="store_true", help="Zufällige Reihenfolge")
    parser.add_argument("--loop", action="store_true", help="Endlosschleife über die Playlist")
    parser.add_argument("--include-clips", action="store_true", help="Auch kurze Test-Ausschnitte mit abspielen")
    args = parser.parse_args()

    if args.list_audio:
        subprocess.run(["mpv", "--audio-device=help"], check=False)
        return

    all_videos = sorted(RENDERS.glob("*.mp4"))
    if args.query:
        q = args.query.lower()
        all_videos = [v for v in all_videos if q in v.name.lower()]

    full_videos = [v for v in all_videos if "_FULL.mp4" in v.name]
    videos = all_videos if (args.include_clips or not full_videos) else full_videos

    if not videos:
        print(f"Keine gerenderten Videos in {RENDERS} gefunden.")
        sys.exit(1)

    if args.shuffle:
        random.shuffle(videos)

    cmd = [
        "mpv",
        "--fs",
        "--vo=dmabuf-wayland",
        "--hwdec=auto",
        "--cursor-autohide=always",
        "--osc=no",
        "--osd-level=0",
        f"--audio-delay={args.audio_delay:.3f}",
    ]

    if args.audio_device == "auto":
        usb_dev = detect_usb_audio_device()
        if usb_dev:
            print(f"[AUDIO] USB-DAC erkannt -> Route Ton über: {usb_dev}")
            cmd.append(f"--audio-device={usb_dev}")
        else:
            print("[AUDIO] Kein USB-DAC erkannt -> Nutze System-Standard (HDMI)")
    elif args.audio_device:
        cmd.append(f"--audio-device={args.audio_device}")

    if args.loop:
        cmd.append("--loop-playlist=inf")

    print(f"[PLAY] Starte {len(videos)} Video(s) im 4K-Zero-Copy-Modus ('q' zum Beenden)...")
    cmd.extend(str(v) for v in videos)
    subprocess.run(cmd, check=False)


if __name__ == "__main__":
    main()