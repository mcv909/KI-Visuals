#!/usr/bin/env python3
"""
AIM // AUTO-RENDER & SLEEP WORKER
Bereinigt abgebrochene MP4s, rendert offene Tracks in 4K (pausiert während Wiedergabe)
und schaltet erst nach leerer Queue + 15 Min. Inaktivität den TV/HDMI in Standby.
"""
import argparse
import os
import signal
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INBOX = ROOT / "music" / "inbox"
LIBRARY = ROOT / "music" / "library"
RENDERS = ROOT / "renders"
PYTHON_BIN = ROOT / ".venv" / "bin" / "python"
RENDERER_SCRIPT = ROOT / "src" / "renderer.py"

AUDIO_EXTS = {".flac", ".wav", ".mp3", ".ogg", ".m4a", ".aac", ".opus"}
ACTIVITY_FILE = Path(f"/tmp/aim_last_activity_{os.getuid()}")
ASLEEP_FLAG = Path(f"/tmp/aim_tv_asleep_{os.getuid()}")


def build_display_env() -> dict[str, str]:
    env = os.environ.copy()
    runtime_dir = Path(f"/run/user/{os.getuid()}")
    if runtime_dir.exists():
        env.setdefault("XDG_RUNTIME_DIR", str(runtime_dir))
        sockets = sorted(p.name for p in runtime_dir.glob("wayland-*") if not p.name.endswith(".lock"))
        if sockets:
            env.setdefault("WAYLAND_DISPLAY", sockets[0])
    return env


def touch_activity() -> None:
    try:
        ACTIVITY_FILE.touch()
    except OSError:
        pass


def get_idle_seconds() -> float:
    if not ACTIVITY_FILE.exists():
        touch_activity()
        return 0.0
    return max(0.0, time.time() - ACTIVITY_FILE.stat().st_mtime)


def is_mpv_playing() -> bool:
    return subprocess.run(
        ["pgrep", "-u", str(os.getuid()), "-x", "mpv"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    ).returncode == 0


def cleanup_corrupt_renders() -> None:
    if not RENDERS.exists():
        return
    for part in RENDERS.glob("*.part.mp4"):
        print(f"[CLEANUP] Entferne temporäre Datei: {part.name}", flush=True)
        part.unlink(missing_ok=True)

    for mp4 in sorted(RENDERS.glob("*.mp4")):
        probe = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=codec_name",
                "-of", "csv=p=0",
                str(mp4),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if probe.returncode != 0 or not probe.stdout.strip():
            print(f"[CLEANUP] Unvollständige Datei gelöscht für Neu-Render: {mp4.name}", flush=True)
            mp4.unlink(missing_ok=True)


def find_pending_tracks(res_key: str) -> list[Path]:
    seen: set[str] = set()
    pending: list[Path] = []
    for folder in (INBOX, LIBRARY):
        if not folder.exists():
            continue
        for track in sorted(folder.iterdir()):
            if track.is_file() and track.suffix.lower() in AUDIO_EXTS and track.stem not in seen:
                seen.add(track.stem)
                if not (RENDERS / f"{track.stem}_{res_key}60_FULL.mp4").exists():
                    pending.append(track)
    return pending


def run_single_render(track: Path, res_key: str) -> None:
    cmd = [
        "nice", "-n", "12",
        str(PYTHON_BIN), "-u", str(RENDERER_SCRIPT),
        track.name, "--res", res_key, "--move-inbox",
    ]
    print(f"[WORKER] Starte {res_key.upper()}-Mastering: {track.name}", flush=True)
    proc = subprocess.Popen(cmd, start_new_session=True)
    paused = False

    try:
        while proc.poll() is None:
            playing = is_mpv_playing()
            if playing and not paused:
                os.killpg(proc.pid, signal.SIGSTOP)
                paused = True
                print("[WORKER] Wiedergabe aktiv -> Renderlauf pausiert.", flush=True)
            elif not playing and paused:
                os.killpg(proc.pid, signal.SIGCONT)
                paused = False
                print("[WORKER] Wiedergabe beendet -> Renderlauf läuft weiter.", flush=True)
            time.sleep(2.0)
    except BaseException:
        if paused:
            os.killpg(proc.pid, signal.SIGCONT)
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait()
        raise

    touch_activity()
    if proc.returncode != 0:
        cleanup_corrupt_renders()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--res", choices=["720p", "1080p", "4k"], default="4k")
    parser.add_argument("--idle-minutes", type=float, default=15.0)
    args = parser.parse_args()

    env = build_display_env()
    touch_activity()
    ASLEEP_FLAG.unlink(missing_ok=True)
    cleanup_corrupt_renders()

    while True:
        if is_mpv_playing():
            touch_activity()
            ASLEEP_FLAG.unlink(missing_ok=True)

        pending = find_pending_tracks(args.res)
        if pending:
            if is_mpv_playing():
                time.sleep(5.0)
                continue
            print(f"[WORKER] Noch {len(pending)} Track(s) in der 4K-Queue.", flush=True)
            run_single_render(pending[0], args.res)
            continue

        if not is_mpv_playing() and get_idle_seconds() >= args.idle_minutes * 60.0:
            if not ASLEEP_FLAG.exists():
                print("[SLEEP] Queue leer & Ruhezeit erreicht -> Schalte HDMI in Standby.", flush=True)
                subprocess.run(["wlopm", "--off", "*"], env=env, check=False)
                ASLEEP_FLAG.touch()

        time.sleep(15.0)


if __name__ == "__main__":
    main()