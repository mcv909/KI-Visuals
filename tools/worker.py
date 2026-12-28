#!/usr/bin/env python3
"""
AIM // QUOTA-, FOLDER-, RES- & STYLE-AWARE WORKER (1080P / 4K HARDENED)
Inkl. Single-Instance-Lock, 3.5-GB-Speicherplatzwächter, 1080p->4K-Upgrade-Cleanup
& Schutz gegen Endlos-Crash-Schleifen.
"""
import argparse
import fcntl
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for extra in (ROOT / "src", ROOT / "tools"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from batch import (
    RES_LABELS,
    RES_RANK,
    clear_cancel,
    consume_one,
    get_cpu_temp,
    get_state,
    normalize_res,
    prune_priorities,
    stop_all,
)
from library import (
    CACHE,
    RENDERS,
    ROOT_FOLDER_LABEL,
    STYLE_CONSTRUCT,
    STYLE_IBPV,
    STYLE_LABELS,
    iter_audio_entries,
    render_filename,
)
from telemetry import emit_log, update_telemetry

STATUS_FILE = CACHE / "render_status.txt"
WORKER_LOCK = CACHE / "aim_worker_instance.lock"
_VENV_PY = ROOT / ".venv" / "bin" / "python"
PYTHON_BIN = _VENV_PY if _VENV_PY.exists() else Path(sys.executable)
RENDERER_SCRIPT = ROOT / "src" / "renderer.py"

ACTIVITY_FILE = Path(f"/tmp/aim_last_activity_{os.getuid()}")
ASLEEP_FLAG = Path(f"/tmp/aim_tv_asleep_{os.getuid()}")
MIN_FREE_GB = 3.5


def free_disk_gb() -> float:
    RENDERS.mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(RENDERS).free / (1024 ** 3)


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
        print(f"[CLEANUP] Entferne unfertige Datei: {part.name}", flush=True)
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
            print(f"[CLEANUP] Defekte Datei entfernt: {mp4.name}", flush=True)
            mp4.unlink(missing_ok=True)


def highest_existing_rank(stem: str, style: str) -> int:
    """Liefert den höchsten vorhandenen Auflösungs-Rang (0=keins, 1=720p, 2=1080p, 3=4k)."""
    if not RENDERS.exists():
        return 0
    for rk in ("4k", "1080p", "720p"):
        candidate = RENDERS / render_filename(stem, rk, style, "_FULL")
        if candidate.exists():
            return RES_RANK[rk]
    return 0


def cleanup_lower_res_masters(stem: str, style: str, new_res: str) -> None:
    """Löscht nach erfolgreichem Upgrade (z.B. auf 4K) ersetzte 1080p/720p-Dateien desselben Stils."""
    new_Master = RENDERS / render_filename(stem, new_res, style, "_FULL")
    if not new_Master.exists():
        return
    target_rank = RES_RANK[new_res]
    for rk, r_val in RES_RANK.items():
        if r_val < target_rank:
            old_file = RENDERS / render_filename(stem, rk, style, "_FULL")
            if old_file.exists():
                old_file.unlink(missing_ok=True)
                print(f"[UPGRADE-CLEANUP] Ersetzte Datei entfernt: {old_file.name} -> {new_res.upper()}", flush=True)
                emit_log(f"upgrade: replaced {rk} -> {new_res.upper()} ({stem[:24]})")


def run_single_render(
    track_path: Path,
    ticket_key: str,
    style: str,
    res_key: str,
    active_tickets: int,
    max_temp: float,
) -> bool:
    st_lbl = STYLE_LABELS.get(style, "(1)")
    res_lbl = RES_LABELS.get(res_key, res_key.upper())
    stem = track_path.stem

    write_status(
        f"{track_path.name} [{st_lbl} @ {res_lbl}] (Queue: {active_tickets} | Frei: {free_disk_gb():.1f}GB)",
        f"Starte {res_lbl} {st_lbl} ({get_cpu_temp():.1f}°C)...",
    )
    cmd = [
        "nice", "-n", "15",
        str(PYTHON_BIN), "-u", str(RENDERER_SCRIPT),
        str(track_path),
        "--res", res_key,
        "--style", style,
        "--move-inbox",
    ]
    print(f"[WORKER] Starte {res_lbl} {st_lbl}: {track_path} (Frei: {free_disk_gb():.1f} GB)", flush=True)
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
                write_status("BATCH GESTOPPT", "Laufender Render sauber abgebrochen.")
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
            elif not should_pause and paused:
                os.killpg(proc.pid, signal.SIGCONT)
                paused = False

            time.sleep(1.5)
    except BaseException:
        if paused:
            os.killpg(proc.pid, signal.SIGCONT)
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait()
        raise

    touch_activity()
    if proc.returncode == 0:
        cleanup_lower_res_masters(stem, style, res_key)
        consume_one(ticket_key, style, res_key)
        return True

    rem_gb_at_crash = free_disk_gb()
    cleanup_corrupt_renders()

    if rem_gb_at_crash < 1.0 or free_disk_gb() < MIN_FREE_GB:
        stop_all()
        msg = f"STOPP WEGEN SPEICHERMANGEL ({free_disk_gb():.1f} GB frei) BEI {track_path.name[:24]}"
        emit_log(f"ERROR: {msg}")
        write_status("SPEICHERPLATZ ERSCHÖPFT", msg)
        update_telemetry(stage="IDLE", detail=msg)
    else:
        consume_one(ticket_key, style, res_key)
        msg = f"ÜBERSPRINGE FEHLERHAFTEN TRACK (Code {proc.returncode}): {track_path.name[:26]}"
        emit_log(f"WARN: {msg}")
        write_status("TRACK-FEHLER ÜBERSPRUNGEN", msg)
        update_telemetry(stage="IDLE", detail=msg)

    time.sleep(5.0)
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="AIM 1080p/4K Auto-Render Worker")
    parser.add_argument("--res", choices=["720p", "1080p", "4k"], default="1080p", help="Fallback-Auflösung")
    parser.add_argument("--idle-minutes", type=float, default=15.0)
    parser.add_argument("--max-temp", type=float, default=78.0)
    args = parser.parse_args()

    CACHE.mkdir(parents=True, exist_ok=True)
    lock_fh = WORKER_LOCK.open("w", encoding="utf-8")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("[WORKER] Es läuft bereits eine andere worker.py-Instanz -> beende Duplikat.", flush=True)
        sys.exit(0)
    lock_fh.write(f"{os.getpid()}\n")
    lock_fh.flush()

    env = build_display_env()
    touch_activity()
    ASLEEP_FLAG.unlink(missing_ok=True)
    clear_cancel()
    cleanup_corrupt_renders()

    while True:
        if is_mpv_playing():
            touch_activity()
            ASLEEP_FLAG.unlink(missing_ok=True)

        entries = iter_audio_entries()
        st = get_state()
        if st["cancel"]:
            clear_cancel()

        batch_res = normalize_res(st.get("res") or args.res)
        batch_rank = RES_RANK[batch_res]

        pend_by_style: dict[str, list[tuple[Path, str, str]]] = {STYLE_CONSTRUCT: [], STYLE_IBPV: []}
        lookup_triples: dict[tuple[str, str, str], tuple[Path, str, str]] = {}
        valid_triples: set[tuple[str, str, str]] = set()

        for p, alb, rk in entries:
            for st_id in (STYLE_CONSTRUCT, STYLE_IBPV):
                cur_rank = highest_existing_rank(p.stem, st_id)
                if cur_rank < batch_rank:
                    pend_by_style[st_id].append((p, alb, rk))
                for target_res, t_rank in RES_RANK.items():
                    if cur_rank < t_rank:
                        for alias in (rk, p.name, p.stem):
                            lookup_triples.setdefault((alias, st_id, target_res), (p, alb, rk))
                            valid_triples.add((alias, st_id, target_res))

        prune_priorities(valid_triples)
        st = get_state()

        chosen_tuple: tuple[Path, str, str] | None = None
        chosen_style: str = st["style"]
        chosen_res: str = batch_res
        ticket_key: str = ""

        # 1) Einzeltrack-Prioritäten (z.B. [1] Standard-Render oder [4] gezieltes 4K-Upgrade)
        for item in st["priority"]:
            t_key = item["track"]
            t_style = item["style"]
            t_res = normalize_res(item.get("res", batch_res))
            found = lookup_triples.get((t_key, t_style, t_res))
            if found:
                chosen_tuple = found
                chosen_style = t_style
                chosen_res = t_res
                ticket_key = t_key
                break

        # 2) Reguläres +10-Batch-Kontingent in der gewählten Batch-Auflösung (1080p oder 4K)
        pend_s1 = pend_by_style[STYLE_CONSTRUCT]
        pend_s2 = pend_by_style[STYLE_IBPV]
        active_pending = pend_s2 if st["style"] == STYLE_IBPV else pend_s1

        if chosen_tuple is None and st["quota"] > 0 and active_pending:
            pref_album = st.get("album", "")
            if pref_album == ROOT_FOLDER_LABEL:
                album_hits = [x for x in active_pending if x[1] == ""]
            elif pref_album:
                album_hits = [x for x in active_pending if x[1] == pref_album]
            else:
                album_hits = []
            chosen_tuple = album_hits[0] if album_hits else active_pending[0]
            chosen_style = st["style"]
            chosen_res = batch_res
            ticket_key = chosen_tuple[2]

        if chosen_tuple is not None:
            avail_gb = free_disk_gb()
            if avail_gb < MIN_FREE_GB:
                stop_all()
                msg = f"QUEUE GESTOPPT: NUR {avail_gb:.1f} GB FREI (MIND. {MIN_FREE_GB:.1f} GB NÖTIG)"
                emit_log(f"disk_guard: {msg}")
                write_status("SPEICHERPLATZ ZU KNAPP", msg)
                update_telemetry(stage="IDLE", detail=msg)
                time.sleep(5.0)
                continue

            t_path, _alb, _rk = chosen_tuple
            active_tickets = st["quota"] + len(st["priority"])
            res_lbl = RES_LABELS.get(chosen_res, chosen_res.upper())

            if is_mpv_playing():
                write_status(
                    f"BATCH BEREIT ({active_tickets} aktiv | {STYLE_LABELS[chosen_style]} @ {res_lbl})",
                    f"Wartet auf Wiedergabe-Ende -> {t_path.name[:34]}",
                )
                time.sleep(3.0)
                continue

            temp = get_cpu_temp()
            if temp >= args.max_temp:
                write_status(f"KÜHLPAUSE ({temp:.1f}°C)", "Warte bis SoC unter 67°C abgekühlt ist...")
                while get_cpu_temp() > 67.0:
                    time.sleep(4.0)

            run_single_render(t_path, ticket_key, chosen_style, chosen_res, active_tickets, args.max_temp)
            continue

        if not active_pending and st["quota"] > 0:
            consume_one()

        idle_sec = get_idle_seconds()
        rem_min = max(0.0, args.idle_minutes - (idle_sec / 60.0))
        res_lbl = RES_LABELS.get(batch_res, batch_res.upper())
        open_info = f"{res_lbl} S1:{len(pend_s1)} S2:{len(pend_s2)} | Frei:{free_disk_gb():.1f}GB"

        if not is_mpv_playing() and idle_sec >= args.idle_minutes * 60.0:
            if not ASLEEP_FLAG.exists():
                write_status("HDMI STANDBY AKTIV", f"Ruhemodus ({open_info})")
                subprocess.run(["wlopm", "--off", "*"], env=env, check=False)
                ASLEEP_FLAG.touch()
        else:
            write_status(
                f"BEREIT ({open_info})",
                f"[B] +10 {res_lbl} | [H] 1080P/4K | [4] 4K-Upgrade | Standby {rem_min:.0f}m",
            )
            update_telemetry(stage="IDLE", detail=f"Bereit ({open_info})")

        time.sleep(3.0)


if __name__ == "__main__":
    main()