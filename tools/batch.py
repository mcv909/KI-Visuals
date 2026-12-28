#!/usr/bin/env python3
"""
AIM // RENDER BATCH CONTROLLER (STYLE-, RES- & ALBUM-AWARE)
Verwaltet Render-Kontingente (+10 Tracks, Einzeltrack-Priorität, 1080p/4K, Stil 1/2 & Album-Fokus).
"""
import argparse
import fcntl
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from library import STYLE_LABELS, normalize_style

CACHE = ROOT / "cache"
QUOTA_FILE = CACHE / "render_quota.json"
LOCK_FILE = CACHE / "render_quota.lock"
STATUS_FILE = CACHE / "render_status.txt"
SETTINGS_PATH = CACHE / "deck_settings.json"

RES_RANK = {"720p": 1, "1080p": 2, "4k": 3}
RES_LABELS = {"720p": "720P", "1080p": "1080P", "4k": "4K"}


def normalize_res(res: str | None) -> str:
    s = str(res or "1080p").strip().lower()
    if s in ("4k", "uhd", "2160", "2160p"):
        return "4k"
    if s in ("720", "720p"):
        return "720p"
    return "1080p"


def get_cpu_temp() -> float:
    try:
        raw = Path("/sys/class/thermal/thermal_zone0/temp").read_text(encoding="utf-8").strip()
        return int(raw) / 1000.0
    except Exception:
        return 0.0


def _preferred_deck_style() -> str:
    if SETTINGS_PATH.exists():
        try:
            s = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            return normalize_style(s.get("visual_style", "1"))
        except Exception:
            pass
    return "1"


def _preferred_deck_res() -> str:
    if SETTINGS_PATH.exists():
        try:
            s = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            return normalize_res(s.get("render_res", "1080p"))
        except Exception:
            pass
    return "1080p"


def _normalize_prio_list(raw_list: list, default_res: str = "1080p") -> list[dict]:
    clean: list[dict] = []
    for item in raw_list:
        if isinstance(item, str) and item:
            clean.append({"track": item, "style": "1", "res": normalize_res(default_res)})
        elif isinstance(item, dict) and item.get("track"):
            clean.append(
                {
                    "track": str(item["track"]),
                    "style": normalize_style(item.get("style", "1")),
                    "res": normalize_res(item.get("res", default_res)),
                }
            )
    return clean


def _default_state() -> dict:
    pref_res = _preferred_deck_res()
    return {
        "quota": 0,
        "style": _preferred_deck_style(),
        "res": pref_res,
        "album": "",
        "priority": [],
        "cancel": False,
    }


def _load_into_state(state: dict) -> dict:
    if not QUOTA_FILE.exists():
        return state
    try:
        loaded = json.loads(QUOTA_FILE.read_text(encoding="utf-8"))
        state["quota"] = max(0, int(loaded.get("quota", 0)))
        state["style"] = normalize_style(loaded.get("style", state["style"]))
        state["res"] = normalize_res(loaded.get("res", state["res"]))
        state["album"] = str(loaded.get("album", ""))
        state["priority"] = _normalize_prio_list(list(loaded.get("priority", [])), default_res=state["res"])
        state["cancel"] = bool(loaded.get("cancel", False))
    except Exception:
        pass
    return state


def _with_lock(fn):
    CACHE.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("w", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            state = _load_into_state(_default_state())
            new_state, result = fn(state)
            tmp = QUOTA_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(new_state, indent=2), encoding="utf-8")
            tmp.replace(QUOTA_FILE)
            return result
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def get_state() -> dict:
    return _load_into_state(_default_state())


def add_quota(
    count: int = 10,
    style: str | None = None,
    album: str | None = None,
    res: str | None = None,
) -> int:
    chosen_style = normalize_style(style if style is not None else _preferred_deck_style())
    chosen_res = normalize_res(res if res is not None else _preferred_deck_res())

    def _upd(s: dict):
        s["quota"] = max(0, s["quota"]) + max(1, count)
        s["style"] = chosen_style
        s["res"] = chosen_res
        if album is not None:
            s["album"] = album
        s["cancel"] = False
        return s, s["quota"] + len(s["priority"])

    return _with_lock(_upd)


def add_priority(track_key: str, style: str = "1", res: str | None = None) -> int:
    st = normalize_style(style)
    target_res = normalize_res(res if res is not None else _preferred_deck_res())

    def _upd(s: dict):
        if track_key:
            # Falls derselbe Track+Stil schon mit kleinerer Auflösung wartet, direkt in-place upgraden
            updated = False
            for item in s["priority"]:
                if item["track"] == track_key and item["style"] == st:
                    if RES_RANK[target_res] > RES_RANK[item["res"]]:
                        item["res"] = target_res
                    updated = True
                    break
            if not updated:
                s["priority"].append({"track": track_key, "style": st, "res": target_res})
        s["cancel"] = False
        return s, s["quota"] + len(s["priority"])

    return _with_lock(_upd)


def consume_one(
    finished_track: str | None = None,
    finished_style: str | None = None,
    finished_res: str | None = None,
) -> int:
    st = normalize_style(finished_style) if finished_style else None
    r_norm = normalize_res(finished_res) if finished_res else None

    def _upd(s: dict):
        if finished_track:
            for idx, item in enumerate(s["priority"]):
                if (
                    item["track"] == finished_track
                    and (st is None or item["style"] == st)
                    and (r_norm is None or item["res"] == r_norm)
                ):
                    s["priority"].pop(idx)
                    return s, s["quota"] + len(s["priority"])
        s["quota"] = max(0, s["quota"] - 1)
        if s["quota"] == 0:
            s["album"] = ""
        return s, s["quota"] + len(s["priority"])

    return _with_lock(_upd)


def prune_priorities(valid_items: set) -> None:
    def _upd(s: dict):
        kept = []
        for it in s["priority"]:
            t3 = (it["track"], it["style"], it["res"])
            t2 = (it["track"], it["style"])
            if t3 in valid_items or t2 in valid_items:
                kept.append(it)
        s["priority"] = kept
        return s, None

    _with_lock(_upd)


def stop_all() -> None:
    def _upd(s: dict):
        s["quota"] = 0
        s["album"] = ""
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
    st_lbl = STYLE_LABELS.get(state["style"], "(1)")
    res_lbl = RES_LABELS.get(state.get("res", "1080p"), "1080P")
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
                reg = str(t.get("glsl", {}).get("regime", ""))[:22]
                detail = (
                    f"[{t.get('done', 0):5d}/{t.get('total', 0)}] {t.get('pct', 0.0):5.1f}% | "
                    f"{t.get('rfps', 0.0):4.1f}fps | ETA {t.get('eta_min', 0.0):4.1f}m | {reg}"
                )
                used_shm = True
            elif stage not in ("", "IDLE"):
                detail = str(t.get("detail", stage))[:52]
                used_shm = True
        except Exception:
            pass

    if not used_shm and STATUS_FILE.exists():
        try:
            lines = STATUS_FILE.read_text(encoding="utf-8").strip().splitlines()
            if len(lines) >= 2:
                detail = lines[1].strip()[:52]
        except OSError:
            pass

    return f"BATCH {st_lbl} [{res_lbl}]: {active_tickets} AKTIV | {temp:4.1f}°C | {detail}"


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
        tk.Label(frame, text=text, fg="#F2F4F8", bg="#0B0C0E", font=("Monospace", 13, "bold")).pack()
        root.geometry("+40+40")
        root.after(2400, root.destroy)
        root.mainloop()
    except Exception:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description="AIM Render-Kontingent Steuerung (1080p / 4K)")
    parser.add_argument("action", choices=["add", "stop", "status"], help="Aktion")
    parser.add_argument("count", nargs="?", type=int, default=10, help="Anzahl Tracks")
    parser.add_argument("--style", choices=["1", "2", "constructivist", "ibpv"], default=None)
    parser.add_argument("--res", choices=["720p", "1080p", "hd", "4k"], default=None, help="Ziel-Auflösung")
    parser.add_argument("--toast", action="store_true")
    args = parser.parse_args()

    if args.action == "add":
        st = normalize_style(args.style if args.style else _preferred_deck_style())
        rs = normalize_res(args.res if args.res else _preferred_deck_res())
        total = add_quota(args.count, style=st, res=rs)
        msg = f"AIM // RENDER +{args.count} [{STYLE_LABELS[st]} @ {RES_LABELS[rs]}] (AKTIV: {total})"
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