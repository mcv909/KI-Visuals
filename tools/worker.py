#!/usr/bin/env python3
"""
AIM // QUOTA-CONTROLLED 4K WORKER & THERMAL GUARD
Rendert nur freigegebene Kontingente (z.B. 10er-Batches oder Prioritäts-Tracks),
schützt den Pi 5 automatisch vor Dauerhitze (>78°C) und steuert den HDMI-Standby.
"""
import argparse
import os
import signal
import subprocess
import time
from pathlib import Path
import sys

from batch import (
     clear_cancel,
    consume_one,
    get_cpu_temp,
    get_state,
    prune_priorities,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from telemetry import emit_log, update_telemetry
INBOX = ROOT / "music" / "inbox"
LIBRARY = ROOT / "music" / "library"
RENDERS = ROOT / "renders"
CACHE = ROOT / "cache"
STATUS_FILE = CACHE / "render_status.txt"
PYTHON_BIN = ROOT / ".venv" / "bin" / "python"
RENDERER_SCRIPT = ROOT / "src" / "renderer.py"

AUDIO_EXTS = {".flac", ".wav", ".mp3", ".ogg", ".m4a", ".aac", ".opus"}
ACTIVITY_FILE = Path(f"/tmp/aim_last_activity_{os.getuid()}")
ASLEEP_FLAG = Path(f"/tmp/aim_tv_asleep_{os.getuid()}")


def write_status(header: str, detail: str) -> None:
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(f"{header}\n{detail}\n", encoding="utf-8")
        tmp.replace(STATUS_FILE)
    except OSError:
        pass


def annotate_status(tag: str) -> None:
    try:
        if STATUS_FILE.exists():
            cur = STATUS_FILE.read_text(encoding="utf-8").strip().splitlines()
            if len(cur) >= 2 and tag not in cur[1]:
                write_status(cur[0], f"{cur[1]}  {tag}")
                return
    except OSError:
        pass
    write_status("AIM // RENDER PAUSIERT", tag)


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
            print(f"[CLEANUP] Unvollständige Datei entfernt: {mp4.name}", flush=True)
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


def run_single_render(track: Path, res_key: str, active_tickets: int, total_open: int, max_temp: float) -> bool:
    """Rendert einen Track. Gibt True zurück, wenn er regulär fertiggestellt wurde."""
    write_status(
        f"{track.name}  (Batch rest: {active_tickets} | Gesamt offen: {total_open})",
        f"Starte {res_key.upper()}-Engine ({get_cpu_temp():.1f}°C)...",
    )
    cmd = [
        "nice", "-n", "15",
        str(PYTHON_BIN), "-u", str(RENDERER_SCRIPT),
        track.name, "--res", res_key, "--move-inbox",
    ]
    print(f"[WORKER] Starte {res_key.upper()}-Mastering ({active_tickets} im Kontingent): {track.name}", flush=True)
    proc = subprocess.Popen(cmd, start_new_session=True)
    paused = False
    thermal_pause = False

    try:
        while proc.poll() is None:
            st = get_state()
            if st["cancel"]:
                if paused:
                    os.killpg(proc.pid, signal.SIGCONT)
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait()
                cleanup_corrupt_renders()
                clear_cancel()
                emit_log("worker: render batch stopped by user (quota=0)")
                update_telemetry(stage="IDLE", detail="Batch manuell gestoppt.")
                write_status("BATCH GESTOPPT", "Laufender Render sauber abgebrochen (Kontingent = 0).")
                print("[WORKER] Render-Batch manuell gestoppt.", flush=True)
                return False

            playing = is_mpv_playing()
            temp = get_cpu_temp()
            if temp >= max_temp + 2.0:
                thermal_pause = True
            elif thermal_pause and temp <= max_temp - 11.0:
                thermal_pause = False

            should_pause = playing or thermal_pause
            if should_pause and not paused:
                os.killpg(proc.pid, signal.SIGSTOP)
                paused = True
                reason = "[TV AKTIV]" if playing else f"[KÜHLPAUSE {temp:.0f}°C]"
                annotate_status(reason)
                print(f"[WORKER] Pausiere Renderlauf {reason}", flush=True)
            elif not should_pause and paused:
                os.killpg(proc.pid, signal.SIGCONT)
                paused = False
                print("[WORKER] Setze Renderlauf fort.", flush=True)

            time.sleep(1.5)
    except BaseException:
        if paused:
            os.killpg(proc.pid, signal.SIGCONT)
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait()
        raise

    touch_activity()
    if proc.returncode == 0:
        consume_one(track.stem)
        return True

    cleanup_corrupt_renders()
    write_status(f"FEHLER BEI {track.name}", f"Exit-Code {proc.returncode}")
    time.sleep(8.0)
    return False


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--res", choices=["720p", "1080p", "4k"], default="4k")
    parser.add_argument("--idle-minutes", type=float, default=15.0)
    parser.add_argument("--max-temp", type=float, default=78.0, help="Kühlpause ab Temperatur in °C")
    args = parser.parse_args()

    env = build_display_env()
    touch_activity()
    ASLEEP_FLAG.unlink(missing_ok=True)
    clear_cancel()
    cleanup_corrupt_renders()

    while True:
        if is_mpv_playing():
            touch_activity()
            ASLEEP_FLAG.unlink(missing_ok=True)

        pending = find_pending_tracks(args.res)
        pending_map = {p.stem: p for p in pending}
        prune_priorities(set(pending_map.keys()))

        st = get_state()
        if st["cancel"]:
            clear_cancel()

        target: Path | None = None
        for prio_stem in st["priority"]:
            if prio_stem in pending_map:
                target = pending_map[prio_stem]
                break
        if target is None and st["quota"] > 0 and pending:
            target = pending[0]

        if target is not None:
            active_tickets = st["quota"] + len(st["priority"])
            if is_mpv_playing():
                write_status(
                    f"BATCH BEREIT ({active_tickets} freigegeben | {len(pending)} offen)",
                    f"Wartet auf Ende der Wiedergabe -> {target.name[:36]}",
                )
                update_telemetry(stage="IDLE", detail=f"Bereit ({open_info})")
                time.sleep(3.0)
                continue

            temp = get_cpu_temp()
            if temp >= args.max_temp:
                write_status(
                    f"KÜHLPAUSE VOR NÄCHSTEM TRACK ({temp:.1f}°C)",
                    "Warte bis SoC unter 67°C abgekühlt ist...",
                )
                while get_cpu_temp() > 67.0:
                    time.sleep(4.0)

            run_single_render(target, args.res, active_tickets, len(pending), args.max_temp)
            continue

        # Kein aktives Render-Kontingent -> Ruhemodus & HDMI-Standby-Timer
        if not pending and (st["quota"] > 0 or st["priority"]):
            consume_one()

        idle_sec = get_idle_seconds()
        rem_min = max(0.0, args.idle_minutes - (idle_sec / 60.0))
        open_info = f"{len(pending)} ungerendert" if pending else "alle fertig"

        if not is_mpv_playing() and idle_sec >= args.idle_minutes * 60.0:
            if not ASLEEP_FLAG.exists():
                write_status("HDMI STANDBY AKTIV", f"Ruhemodus ({open_info}) - Tastendruck weckt TV.")
                subprocess.run(["wlopm", "--off", "*"], env=env, check=False)
                ASLEEP_FLAG.touch()
        else:
            write_status(
                f"BEREIT ({open_info})",
                f"Warte auf '[B] +10' (TV-Standby in {rem_min:.0f}m)",
            )

        time.sleep(3.0)


if __name__ == "__main__":
    main()