#!/usr/bin/env python3
"""4K-HEVC Vollbild-Jukebox für Schreibtisch, Wohnzimmer & SSH-Fernsteuerung."""
import argparse
import os
import random
import subprocess
import sys
from pathlib import Path

RENDERS = Path(__file__).resolve().parent.parent / "renders"
USB_KEYWORDS = ("codec", "uca222", "uca202", "pcm2902", "burr-brown", "usb")


def build_display_env() -> dict[str, str]:
    """Verbindet SSH-Sessions automatisch mit dem aktiven Wayland-TV und PipeWire-Bus."""
    env = os.environ.copy()
    runtime_dir = Path(f"/run/user/{os.getuid()}")
    if "XDG_RUNTIME_DIR" not in env and runtime_dir.exists():
        env["XDG_RUNTIME_DIR"] = str(runtime_dir)

    if "WAYLAND_DISPLAY" not in env and runtime_dir.exists():
        sockets = sorted(
            p.name for p in runtime_dir.glob("wayland-*") if not p.name.endswith(".lock")
        )
        if sockets:
            env["WAYLAND_DISPLAY"] = sockets[0]
    return env


def detect_usb_audio_device(env: dict[str, str]) -> str | None:
    """Sucht in mpv nach einem angeschlossenen USB-DAC (z.B. Behringer UCA222 / TI PCM2902)."""
    proc = subprocess.run(
        ["mpv", "--audio-device=help"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
        check=False,
    )
    for prefix in ("'pipewire/", "'alsa/"):
        for line in proc.stdout.splitlines():
            stripped = line.strip()
            if stripped.startswith(prefix) and any(k in stripped.lower() for k in USB_KEYWORDS):
                if "insta360" in stripped.lower():
                    continue
                return stripped.split("'")[1]
    return None


def stop_running_mpv() -> None:
    subprocess.run(["pkill", "-x", "mpv"], check=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="4K Hardware-HEVC Wohnzimmer-Player (SSH-fähig)")
    parser.add_argument("query", nargs="?", default=None, help="Teilname des Videos (leer = ganze Playlist)")
    parser.add_argument("--list-audio", action="store_true", help="Alle Audio-Ausgänge auflisten")
    parser.add_argument("--audio-device", default="auto", help="'auto' (UCA222 falls erkannt) oder Device-String")
    parser.add_argument("--audio-delay", type=float, default=0.0, help="Audio-Offset in Sekunden (z.B. 0.045)")
    parser.add_argument("--shuffle", action="store_true", help="Zufällige Reihenfolge")
    parser.add_argument("--loop", action="store_true", help="Endlosschleife über die Playlist")
    parser.add_argument("--include-clips", action="store_true", help="Auch kurze Test-Ausschnitte abspielen")
    parser.add_argument("--bg", action="store_true", help="Entkoppelt auf dem TV starten (MacBook zuklappbar)")
    parser.add_argument("--stop", action="store_true", help="Laufende Wiedergabe auf dem TV beenden")
    args = parser.parse_args()

    env = build_display_env()

    if args.stop:
        stop_running_mpv()
        print("[STOP] Wiedergabe auf dem TV beendet.")
        return

    if args.list_audio:
        subprocess.run(["mpv", "--audio-device=help"], env=env, check=False)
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
        usb_dev = detect_usb_audio_device(env)
        if usb_dev:
            print(f"[AUDIO] USB-DAC erkannt -> Route Ton über: {usb_dev}")
            cmd.append(f"--audio-device={usb_dev}")
        else:
            print("[AUDIO] Kein USB-DAC erkannt -> Nutze System-Standard (HDMI)")
    elif args.audio_device:
        cmd.append(f"--audio-device={args.audio_device}")

    if args.loop:
        cmd.append("--loop-playlist=inf")

    cmd.extend(str(v) for v in videos)

    if args.bg:
        stop_running_mpv()
        subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        print(f"[BG-PLAY] {len(videos)} Video(s) laufen jetzt entkoppelt auf dem TV (--stop zum Beenden).")
    else:
        print(f"[PLAY] Starte {len(videos)} Video(s) ('q' zum Beenden)...")
        subprocess.run(cmd, env=env, check=False)


if __name__ == "__main__":
    main()