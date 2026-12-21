#!/usr/bin/env python3
"""
AIM // RENDER BATCH CONTROLLER
Steuert das Render-Kontingent (z.B. +10 Tracks, Einzeltrack-Priorität, Stopp)
für Desktop-Icons, AIM // DECK und SSH inkl. kurzem OSD-Toast auf dem Desktop.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "cache"
QUOTA_FILE = CACHE / "render_quota.json"
LOCK_FILE = CACHE / "render_quota.lock"
STATUS_FILE = CACHE / "render_status.txt"


def get_cpu_temp() -> float:
    try:
        raw = Path("/sys/class/thermal/thermal_zone0/temp").read_text(encoding="utf-8").strip()
        return int(raw) / 1000.0
    except Exception:
        return 0.0


def _with_lock(fn):
    CACHE.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("w", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            state = {"quota": 0, "priority": [], "cancel": False}
            if QUOTA_FILE.exists():
                try:
                    loaded = json.loads(QUOTA_FILE.read_text(encoding="utf-8"))
                    state["quota"] = max(0, int(loaded.get("quota", 0)))
                    state["priority"] = list(loaded.get("priority", []))
                    state["cancel"] = bool(loaded.get("cancel", False))
                except Exception:
                    pass
            new_state, result = fn(state)
            tmp = QUOTA_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(new_state, indent=2), encoding="utf-8")
            tmp.replace(QUOTA_FILE)
            return result
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def get_state() -> dict:
    return _with_lock(lambda s: (s, dict(s)))


def add_quota(count: int = 10) -> int:
    def _upd(s: dict):
        s["quota"] = max(0, s["quota"]) + max(1, count)
        s["cancel"] = False
        return s, s["quota"]

    return _with_lock(_upd)


def add_priority(stem: str) -> int:
    def _upd(s: dict):
        if stem and stem not in s["priority"]:
            s["priority"].append(stem)
        s["cancel"] = False
        return s, s["quota"] + len(s["priority"])

    return _with_lock(_upd)


def consume_one(finished_stem: str | None = None) -> int:
    def _upd(s: dict):
        if finished_stem and finished_stem in s["priority"]:
            s["priority"].remove(finished_stem)
        else:
            s["quota"] = max(0, s["quota"] - 1)
        return s, s["quota"] + len(s["priority"])

    return _with_lock(_upd)


def prune_priorities(valid_stems: set[str]) -> None:
    def _upd(s: dict):
        s["priority"] = [st for st in s["priority"] if st in valid_stems]
        return s, None

    _with_lock(_upd)


def stop_all() -> None:
    def _upd(s: dict):
        s["quota"] = 0
        s["priority"] = []
        s["cancel"] = True
        return s, None

    _with_lock(_upd)


def clear_cancel() -> None:
    def _upd(s: dict):
        s["cancel"] = False
        return s, None

    _with_lock(_upd)


def read_summary() -> str:
    state = get_state()
    active_tickets = state["quota"] + len(state["priority"])
    temp = get_cpu_temp()
    detail = "STANDBY"

    shm_dir = Path("/dev/shm") if Path("/dev/shm").is_dir() else Path("/tmp")
    telem_file = shm_dir / f"aim_telemetry_{os.getuid()}.json"
    used_shm = False

    if telem_file.exists():
        try:
            t = json.loads(telem_file.read_text(encoding="utf-8"))
            stage = str(t.get("stage", "IDLE"))
            if stage not in ("", "IDLE") and "frame" in t:
                reg = str(t.get("glsl", {}).get("regime", ""))[:14]
                detail = (
                    f"[{t.get('done', 0):5d}/{t.get('total', 0)}] {t.get('pct', 0.0):5.1f}% | "
                    f"{t.get('rfps', 0.0):4.2f}fps | ETA {t.get('eta_min', 0.0):5.1f}m | {reg}"
                )
                used_shm = True
            elif stage not in ("", "IDLE"):
                detail = str(t.get("detail", stage))[:56]
                used_shm = True
        except Exception:
            pass

    if not used_shm and STATUS_FILE.exists():
        try:
            lines = STATUS_FILE.read_text(encoding="utf-8").strip().splitlines()
            if len(lines) >= 2:
                detail = lines[1].strip()[:56]
        except OSError:
            pass

    return f"BATCH: {active_tickets} AKTIV  |  TEMP: {temp:4.1f}°C  |  {detail}"


def show_toast(text: str, accent: str = "#B8FF1A") -> None:
    if "DISPLAY" not in os.environ and not Path("/tmp/.X11-unix/X0").exists():
        return
    os.environ.setdefault("DISPLAY", ":0")
    try:
        import tkinter as tk

        root = tk.Tk()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=accent)
        frame = tk.Frame(root, bg="#0B0C0E", padx=20, pady=12)
        frame.pack(padx=2, pady=2)
        lbl = tk.Label(
            frame,
            text=text,
            fg="#F2F4F8",
            bg="#0B0C0E",
            font=("Monospace", 13, "bold"),
        )
        lbl.pack()
        root.geometry("+40+40")
        root.after(2400, root.destroy)
        root.mainloop()
    except Exception:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description="AIM Render-Kontingent Steuerung")
    parser.add_argument("action", choices=["add", "stop", "status"], help="Aktion")
    parser.add_argument("count", nargs="?", type=int, default=10, help="Anzahl Tracks (Standard: 10)")
    parser.add_argument("--toast", action="store_true", help="Kurzes Desktop-Banner anzeigen")
    args = parser.parse_args()

    if args.action == "add":
        total = add_quota(args.count)
        msg = f"AIM // RENDER +{args.count} FREIGEGEBEN (AKTIVE QUEUE: {total} TRACKS)"
        print(msg)
        if args.toast:
            show_toast(msg, accent="#B8FF1A")
    elif args.action == "stop":
        stop_all()
        msg = "AIM // RENDER-QUEUE GESTOPPT (KONTINGENT = 0)"
        print(msg)
        if args.toast:
            show_toast(msg, accent="#FF2E12")
    else:
        print(read_summary())


if __name__ == "__main__":
    main()