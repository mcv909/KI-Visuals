#!/usr/bin/env python3
"""
AIM // DECK - Konstruktivistischer 4K-Vollbild-Mediaplayer (100% Tastatursteuerung).
Vereint 4K60-HEVC-Master (renders/) und Audio-Tracks (music/inbox & music/library)
inkl. Auto-UCA222-Routing, Live-Audio-Sync und .npz-Telemetrie-Vorschau.
"""
import json
import os
import random
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

try:
    import tkinter as tk
except ImportError:
    print("Tkinter fehlt. Bitte einmal installieren: sudo apt install -y python3-tk")
    sys.exit(1)

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
RENDERS = ROOT / "renders"
INBOX = ROOT / "music" / "inbox"
LIBRARY = ROOT / "music" / "library"
CACHE = ROOT / "cache"

SETTINGS_PATH = CACHE / "deck_settings.json"
MPV_INPUT_CONF = CACHE / "mpv_deck_input.conf"
IPC_SOCK = Path(f"/tmp/aim_deck_mpv_{os.getuid()}.sock")

AUDIO_EXTS = {".flac", ".wav", ".mp3", ".ogg", ".m4a", ".aac", ".opus"}
USB_KEYWORDS = ("codec", "uca222", "uca202", "pcm2902", "burr-brown", "usb")

BG_MAIN = "#050505"
BG_PANEL = "#0B0C0E"
BG_SEL = "#17191E"
FG_WHITE = "#F2F4F8"
FG_DIM = "#6E737B"
FG_GRID = "#23262D"
ACCENT_DEFAULT = "#FF2E12"

ACCENT_HEX = {
    "SIGNAL_RED": "#FF2E12",
    "SODIUM_AMBER": "#FFA60D",
    "ICE_CYAN": "#0DE0FF",
    "ACID_PHOSPHOR": "#B8FF1A",
    "PURE_MONO": "#F2F4F8",
}

MPV_KEYMAP = """
SPACE cycle pause
LEFT seek -10
RIGHT seek 10
Shift+LEFT seek -30
Shift+RIGHT seek 30
UP add volume 5
DOWN add volume -5
0 add volume 5
9 add volume -5
m cycle mute
n playlist-next
p playlist-prev
PGDWN playlist-next
PGUP playlist-prev
> playlist-next
< playlist-prev
+ add audio-delay 0.005
= add audio-delay 0.005
- add audio-delay -0.005
i show-text "${playlist-pos-1}/${playlist-count} // ${media-title}\\n${time-pos} / ${duration}   |   VOL: ${volume}%   |   SYNC: ${audio-delay}" 2500
TAB show-text "${playlist-pos-1}/${playlist-count} // ${media-title}\\n${time-pos} / ${duration}   |   VOL: ${volume}%   |   SYNC: ${audio-delay}" 2500
q quit
ESC quit
BS quit
"""


@dataclass
class TrackItem:
    stem: str
    audio_path: Path | None
    video_path: Path | None
    badge: str  # "4K", "HD", "720", "AUD"
    npz_path: Path | None
    json_path: Path | None


def build_display_env() -> dict[str, str]:
    env = os.environ.copy()
    runtime_dir = Path(f"/run/user/{os.getuid()}")
    if "XDG_RUNTIME_DIR" not in env and runtime_dir.exists():
        env["XDG_RUNTIME_DIR"] = str(runtime_dir)
    if "WAYLAND_DISPLAY" not in env and runtime_dir.exists():
        sockets = sorted(p.name for p in runtime_dir.glob("wayland-*") if not p.name.endswith(".lock"))
        if sockets:
            env["WAYLAND_DISPLAY"] = sockets[0]
    return env


def list_mpv_audio_devices(env: dict[str, str]) -> list[tuple[str, str]]:
    """Liefert [(mpv_id, label), ...] für PipeWire/ALSA-Ausgänge."""
    devices = [("auto", "AUTO (UCA222 -> HDMI)")]
    proc = subprocess.run(
        ["mpv", "--audio-device=help"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
        check=False,
    )
    for line in proc.stdout.splitlines():
        s = line.strip()
        if s.startswith(("'pipewire/", "'alsa/")):
            if "insta360" in s.lower():
                continue
            parts = s.split("'", 2)
            if len(parts) >= 3:
                dev_id = parts[1]
                desc = parts[2].strip().strip("()")
                short = desc[:34] if desc else dev_id
                devices.append((dev_id, short))
    return devices


def resolve_auto_usb(devices: list[tuple[str, str]]) -> tuple[str | None, str]:
    for prefix in ("pipewire/", "alsa/"):
        for dev_id, desc in devices[1:]:
            combined = f"{dev_id} {desc}".lower()
            if dev_id.startswith(prefix) and any(k in combined for k in USB_KEYWORDS):
                return dev_id, f"USB: {desc[:22]}"
    return None, "DEFAULT (HDMI)"


class AimDeck:
    def __init__(self) -> None:
        self.env = build_display_env()
        CACHE.mkdir(parents=True, exist_ok=True)
        MPV_INPUT_CONF.write_text(MPV_KEYMAP.strip() + "\n", encoding="utf-8")

        self.settings = self._load_settings()
        self.audio_devices = list_mpv_audio_devices(self.env)
        self.dev_index = 0
        saved_dev = self.settings.get("audio_device", "auto")
        for idx, (d_id, _) in enumerate(self.audio_devices):
            if d_id == saved_dev:
                self.dev_index = idx
                break

        self.volume: int = int(self.settings.get("volume", 85))
        self.audio_delay: float = float(self.settings.get("audio_delay", 0.0))
        self.shuffle: bool = bool(self.settings.get("shuffle", False))
        self.loop_mode: str = str(self.settings.get("loop_mode", "ALL"))  # OFF, ALL, ONE
        self.videos_only: bool = bool(self.settings.get("videos_only", False))

        self.all_tracks: list[TrackItem] = []
        self.filtered_tracks: list[TrackItem] = []
        self.blueprint_cache: dict[str, dict] = {}
        self.selected_idx: int = 0
        self.scroll_top: int = 0

        self.filter_active: bool = False
        self.filter_query: str = ""

        # Playback State
        self.proc: subprocess.Popen | None = None
        self.play_mode: str = "IDLE"  # IDLE, VIDEO, AUDIO
        self.active_playlist: list[TrackItem] = []
        self.playing_stem: str = ""
        self.time_pos: float = 0.0
        self.duration: float = 0.0
        self.paused: bool = False
        self.last_ipc_sync: float = 0.0
        self.status_msg: str = "READY"

        # Tkinter Fullscreen Setup
        self.root = tk.Tk()
        self.root.title("AIM // DECK")
        self.root.configure(bg=BG_MAIN)
        self.root.attributes("-fullscreen", True)
        self.root.config(cursor="none")

        self.width = max(1280, self.root.winfo_screenwidth())
        self.height = max(720, self.root.winfo_screenheight())

        self.canvas = tk.Canvas(
            self.root,
            bg=BG_MAIN,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack(fill=tk.BOTH, expand=True)

        self.canvas.bind("<Configure>", self._on_resize)
        self.root.bind("<KeyPress>", self._on_key)
        self.root.protocol("WM_DELETE_WINDOW", self.quit_deck)

        self.rescan_library()
        self._tick()

    def _load_settings(self) -> dict:
        if SETTINGS_PATH.exists():
            try:
                return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _save_settings(self) -> None:
        payload = {
            "volume": self.volume,
            "audio_delay": round(self.audio_delay, 3),
            "shuffle": self.shuffle,
            "loop_mode": self.loop_mode,
            "videos_only": self.videos_only,
            "audio_device": self.audio_devices[self.dev_index][0],
        }
        try:
            SETTINGS_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def rescan_library(self) -> None:
        audio_map: dict[str, Path] = {}
        for folder in (LIBRARY, INBOX):
            if folder.exists():
                for p in sorted(folder.iterdir()):
                    if p.is_file() and p.suffix.lower() in AUDIO_EXTS:
                        audio_map.setdefault(p.stem, p)

        video_map: dict[str, tuple[Path, str]] = {}
        if RENDERS.exists():
            for p in sorted(RENDERS.glob("*.mp4")):
                if p.name.endswith(".part.mp4"):
                    continue
                # Ignoriere Dateien, in die ffmpeg gerade noch aktiv schreibt (< 8s alt)
                if time.time() - p.stat().st_mtime < 8.0:
                    continue
                for tag, badge in (("_4k60_FULL", "4K"), ("_1080p60_FULL", "HD"), ("_720p60_FULL", "720")):
                    if p.stem.endswith(tag):
                        base = p.stem[: -len(tag)]
                        prev = video_map.get(base)
                        rank = {"4K": 3, "HD": 2, "720": 1}
                        if prev is None or rank[badge] > rank[prev[1]]:
                            video_map[base] = (p, badge)

        all_stems = sorted(set(audio_map.keys()) | set(video_map.keys()), key=str.lower)
        items: list[TrackItem] = []
        for stem in all_stems:
            a_path = audio_map.get(stem)
            v_info = video_map.get(stem)
            v_path = v_info[0] if v_info else None
            badge = v_info[1] if v_info else "AUD"
            npz = CACHE / f"{stem}.npz"
            js = CACHE / f"{stem}.director.json"
            items.append(
                TrackItem(
                    stem=stem,
                    audio_path=a_path,
                    video_path=v_path,
                    badge=badge,
                    npz_path=npz if npz.exists() else None,
                    json_path=js if js.exists() else None,
                )
            )

        self.all_tracks = items
        self._apply_filter()
        n_4k = sum(1 for t in items if t.badge == "4K")
        self.status_msg = f"BIBLIOTHEK GELADEN: {len(items)} TRACKS ({n_4k}x 4K MASTER)"

    def _apply_filter(self) -> None:
        q = self.filter_query.strip().lower()
        res = self.all_tracks
        if self.videos_only:
            res = [t for t in res if t.video_path is not None]
        if q:
            res = [t for t in res if q in t.stem.lower()]
        self.filtered_tracks = res
        if self.selected_idx >= len(self.filtered_tracks):
            self.selected_idx = max(0, len(self.filtered_tracks) - 1)

    def _get_blueprint(self, item: TrackItem) -> dict:
        if item.stem in self.blueprint_cache:
            return self.blueprint_cache[item.stem]

        info = {
            "duration": 0.0,
            "scenes": 0,
            "accent": ACCENT_DEFAULT,
            "accent_name": "SIGNAL_RED",
            "bars_sub": np.zeros(96, dtype=np.float32),
            "bars_glitch": np.zeros(96, dtype=np.float32),
            "sub_curve": None,
            "kick_curve": None,
            "glitch_curve": None,
            "fps": 60,
        }

        if item.json_path and item.json_path.exists():
            try:
                meta = json.loads(item.json_path.read_text(encoding="utf-8"))
                info["duration"] = float(meta.get("duration_sec", 0.0))
                info["scenes"] = int(meta.get("total_scenes", 0))
                acc_name = str(meta.get("accent", "SIGNAL_RED"))
                info["accent_name"] = acc_name
                info["accent"] = ACCENT_HEX.get(acc_name, ACCENT_DEFAULT)
            except Exception:
                pass

        if item.npz_path and item.npz_path.exists():
            try:
                with np.load(item.npz_path, allow_pickle=False) as z:
                    info["duration"] = float(z["duration_sec"])
                    info["fps"] = int(z["fps"])
                    sub = z["sub_pressure"].astype(np.float32)
                    kick = z["kick_gate"].astype(np.float32)
                    glitch = z["micro_glitch"].astype(np.float32)
                    n = len(sub)
                    if n >= 96:
                        edges = np.linspace(0, n, 97, dtype=np.int32)
                        b_sub = np.array([np.mean(sub[edges[i] : edges[i + 1]]) for i in range(96)], dtype=np.float32)
                        b_gl = np.array([np.max(glitch[edges[i] : edges[i + 1]]) for i in range(96)], dtype=np.float32)
                        info["bars_sub"] = b_sub
                        info["bars_glitch"] = b_gl
                    # Kompakte 15-Hz-Kurven für Live-Audio-Telemetrie im RAM halten (~35 KB pro Track)
                    info["sub_curve"] = sub[::4].copy()
                    info["kick_curve"] = kick[::4].copy()
                    info["glitch_curve"] = glitch[::4].copy()
            except Exception:
                pass

        self.blueprint_cache[item.stem] = info
        return info

    def _ipc_request(self, command: list) -> object | None:
        if not IPC_SOCK.exists():
            return None
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(0.025)
        try:
            sock.connect(str(IPC_SOCK))
            payload = (json.dumps({"command": command}) + "\n").encode("utf-8")
            sock.sendall(payload)
            data = b""
            while not data.endswith(b"\n"):
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
            for line in data.decode("utf-8", errors="ignore").splitlines():
                msg = json.loads(line)
                if "error" in msg:
                    return msg.get("data")
        except Exception:
            return None
        finally:
            sock.close()
        return None

    def stop_playback(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self._ipc_request(["quit"])
            try:
                self.proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
        self.proc = None
        if IPC_SOCK.exists():
            try:
                IPC_SOCK.unlink()
            except OSError:
                pass
        self.play_mode = "IDLE"
        self.playing_stem = ""
        self.paused = False

    def _audio_device_args(self) -> tuple[list[str], str]:
        dev_id, label = self.audio_devices[self.dev_index]
        if dev_id == "auto":
            usb_id, usb_label = resolve_auto_usb(self.audio_devices)
            if usb_id:
                return [f"--audio-device={usb_id}"], usb_label
            return [], usb_label
        return [f"--audio-device={dev_id}"], label[:24]

    def start_selected(self, force_audio_only: bool = False) -> None:
        if not self.filtered_tracks:
            return
        chosen = self.filtered_tracks[self.selected_idx]
        use_video = (chosen.video_path is not None) and (not force_audio_only)

        if use_video:
            pool = [t for t in self.filtered_tracks if t.video_path is not None]
        else:
            pool = [t for t in self.filtered_tracks if (t.audio_path or t.video_path)]

        if not pool:
            return

        if self.shuffle:
            rest = [t for t in pool if t.stem != chosen.stem]
            random.shuffle(rest)
            playlist = [chosen] + rest
        else:
            start_pos = next((i for i, t in enumerate(pool) if t.stem == chosen.stem), 0)
            playlist = pool[start_pos:] + pool[:start_pos]

        self.stop_playback()
        self.active_playlist = playlist
        dev_args, _ = self._audio_device_args()

        loop_args: list[str] = []
        if self.loop_mode == "ONE":
            loop_args.append("--loop-file=inf")
        elif self.loop_mode == "ALL":
            loop_args.append("--loop-playlist=inf")

        if use_video:
            cmd = [
                "mpv",
                "--fs",
                "--vo=dmabuf-wayland",
                "--hwdec=auto",
                "--cursor-autohide=always",
                "--osc=no",
                "--osd-level=1",
                "--osd-duration=1400",
                "--osd-font=Monospace",
                "--osd-font-size=22",
                "--osd-color=#F2F4F8",
                "--osd-back-color=#D0050505",
                "--osd-border-size=1",
                "--osd-bar-h=1.2",
                "--osd-bar-w=60",
                f"--volume={self.volume}",
                f"--audio-delay={self.audio_delay:.3f}",
                f"--input-conf={MPV_INPUT_CONF}",
                f"--input-ipc-server={IPC_SOCK}",
                *dev_args,
                *loop_args,
                *(str(t.video_path) for t in playlist if t.video_path),
            ]
            self.play_mode = "VIDEO"
            self.playing_stem = chosen.stem
            self.status_msg = f"4K ZERO-COPY AKTIV // {chosen.stem}"
        else:
            files = [str(t.audio_path or t.video_path) for t in playlist]
            cmd = [
                "mpv",
                "--no-video",
                "--really-quiet",
                f"--volume={self.volume}",
                f"--audio-delay={self.audio_delay:.3f}",
                f"--input-ipc-server={IPC_SOCK}",
                *dev_args,
                *loop_args,
                *files,
            ]
            self.play_mode = "AUDIO"
            self.playing_stem = chosen.stem
            self.time_pos = 0.0
            self.status_msg = f"AUDIO DECK AKTIV // {chosen.stem}"

        self.proc = subprocess.Popen(
            cmd,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _on_resize(self, event) -> None:
        self.width = max(640, event.width)
        self.height = max(480, event.height)
        self._draw()

    def _on_key(self, event) -> None:
        key = event.keysym
        ch = event.char

        if self.filter_active:
            if key in ("Escape",):
                self.filter_query = ""
                self.filter_active = False
                self._apply_filter()
            elif key in ("Return", "KP_Enter", "Down", "Up"):
                self.filter_active = False
            elif key == "BackSpace":
                self.filter_query = self.filter_query[:-1]
                self._apply_filter()
            elif ch and ch.isprintable():
                self.filter_query += ch
                self._apply_filter()
            self._draw()
            return

        n = len(self.filtered_tracks)
        if key in ("Up", "k") and n > 0:
            self.selected_idx = (self.selected_idx - 1) % n
        elif key in ("Down", "j") and n > 0:
            self.selected_idx = (self.selected_idx + 1) % n
        elif key == "Prior" and n > 0:  # PageUp
            self.selected_idx = max(0, self.selected_idx - 12)
        elif key == "Next" and n > 0:  # PageDown
            self.selected_idx = min(n - 1, self.selected_idx + 12)
        elif key in ("Home",) and n > 0:
            self.selected_idx = 0
        elif key in ("End",) and n > 0:
            self.selected_idx = n - 1
        elif key in ("Return", "KP_Enter"):
            self.start_selected(force_audio_only=False)
        elif ch == "a":
            self.start_selected(force_audio_only=True)
        elif key == "space":
            if self.play_mode == "AUDIO":
                self._ipc_request(["cycle", "pause"])
            else:
                self.start_selected(force_audio_only=False)
        elif ch == "x" or key == "Escape":
            if self.filter_query:
                self.filter_query = ""
                self._apply_filter()
            elif self.play_mode != "IDLE":
                self.stop_playback()
                self.status_msg = "STOPPED"
        elif key == "Left" and self.play_mode == "AUDIO":
            self._ipc_request(["seek", -10, "relative"])
        elif key == "Right" and self.play_mode == "AUDIO":
            self._ipc_request(["seek", 10, "relative"])
        elif ch == "n" and self.play_mode == "AUDIO":
            self._ipc_request(["playlist-next"])
        elif ch == "p" and self.play_mode == "AUDIO":
            self._ipc_request(["playlist-prev"])
        elif ch in ("0", "*") or (key == "Right" and self.play_mode == "IDLE"):
            self._adjust_volume(5)
        elif ch in ("9", "(") or (key == "Left" and self.play_mode == "IDLE"):
            self._adjust_volume(-5)
        elif ch in ("+", "="):
            self._adjust_delay(0.005)
        elif ch == "-":
            self._adjust_delay(-0.005)
        elif ch == "s":
            self.shuffle = not self.shuffle
            self._save_settings()
        elif ch == "l":
            modes = ["OFF", "ALL", "ONE"]
            self.loop_mode = modes[(modes.index(self.loop_mode) + 1) % len(modes)]
            self._save_settings()
        elif ch == "v":
            self.videos_only = not self.videos_only
            self._apply_filter()
            self._save_settings()
        elif ch == "o":
            self.dev_index = (self.dev_index + 1) % len(self.audio_devices)
            self._save_settings()
            _, lbl = self._audio_device_args()
            self.status_msg = f"AUDIO-AUSGANG -> {lbl}"
            if self.play_mode == "AUDIO":
                self.start_selected(force_audio_only=True)
        elif ch == "/":
            self.filter_active = True
        elif ch == "r":
            self.blueprint_cache.clear()
            self.rescan_library()
        elif ch == "q":
            self.quit_deck()
            return

        self._draw()

    def _adjust_volume(self, delta: int) -> None:
        self.volume = max(0, min(130, self.volume + delta))
        if self.play_mode != "IDLE":
            self._ipc_request(["set_property", "volume", self.volume])
        self._save_settings()

    def _adjust_delay(self, delta: float) -> None:
        self.audio_delay = max(-0.500, min(0.500, round(self.audio_delay + delta, 3)))
        if self.play_mode != "IDLE":
            self._ipc_request(["set_property", "audio-delay", self.audio_delay])
        self._save_settings()

    def _tick(self) -> None:
        now = time.perf_counter()

        if self.proc is not None:
            if self.proc.poll() is not None:
                was_video = self.play_mode == "VIDEO"
                self.stop_playback()
                self._save_settings()
                self.status_msg = "READY"
                if was_video:
                    self.root.lift()
                    self.root.focus_force()
            elif self.play_mode == "VIDEO" and (now - self.last_ipc_sync > 0.7):
                self.last_ipc_sync = now
                vol = self._ipc_request(["get_property", "volume"])
                dly = self._ipc_request(["get_property", "audio-delay"])
                if isinstance(vol, (int, float)):
                    self.volume = int(round(vol))
                if isinstance(dly, (int, float)):
                    self.audio_delay = round(float(dly), 3)
            elif self.play_mode == "AUDIO":
                if now - self.last_ipc_sync > 0.15:
                    dt = now - self.last_ipc_sync
                    self.last_ipc_sync = now
                    t_pos = self._ipc_request(["get_property", "time-pos"])
                    dur = self._ipc_request(["get_property", "duration"])
                    p_state = self._ipc_request(["get_property", "pause"])
                    p_idx = self._ipc_request(["get_property", "playlist-pos"])
                    if isinstance(t_pos, (int, float)):
                        self.time_pos = float(t_pos)
                    elif not self.paused:
                        self.time_pos += dt
                    if isinstance(dur, (int, float)) and dur > 0:
                        self.duration = float(dur)
                    if isinstance(p_state, bool):
                        self.paused = p_state
                    if isinstance(p_idx, int) and 0 <= p_idx < len(self.active_playlist):
                        self.playing_stem = self.active_playlist[p_idx].stem
                elif not self.paused:
                    self.time_pos += 0.04

        if self.play_mode != "VIDEO":
            self._draw()

        interval = 40 if self.play_mode == "AUDIO" else 220
        self.root.after(interval, self._tick)

    @staticmethod
    def _fmt_time(sec: float) -> str:
        s = max(0, int(sec))
        return f"{s // 60:02d}:{s % 60:02d}"

    def _draw(self) -> None:
        c = self.canvas
        c.delete("all")

        w, h = self.width, self.height
        sc = max(0.85, min(2.2, h / 1080.0))
        pad = int(28 * sc)

        f_title = ("Monospace", int(15 * sc), "bold")
        f_meta = ("Monospace", int(11 * sc))
        f_row = ("Monospace", int(12 * sc))
        f_row_b = ("Monospace", int(12 * sc), "bold")
        f_small = ("Monospace", int(10 * sc))

        # Aktuelles Akzentprofil bestimmen
        active_item = None
        if self.filtered_tracks:
            active_item = self.filtered_tracks[self.selected_idx]
        bp = self._get_blueprint(active_item) if active_item else None
        accent = bp["accent"] if bp else ACCENT_DEFAULT

        # === HEADER ===
        hdr_y = pad + int(34 * sc)
        c.create_text(
            pad, pad + int(12 * sc),
            text="AIM // CONSTRUCTIVIST MEDIA DECK",
            fill=FG_WHITE, font=f_title, anchor="w",
        )

        _, out_label = self._audio_device_args()
        v_filter_tag = "4K/HD ONLY" if self.videos_only else "ALL MEDIA"
        telemetry = (
            f"OUT: {out_label}   |   VOL: {self.volume:3d}%   |   "
            f"SYNC: {self.audio_delay * 1000:+4.0f}ms   |   "
            f"SHUFFLE: {'ON ' if self.shuffle else 'OFF'}   |   "
            f"LOOP: {self.loop_mode:<3}   |   VIEW: {v_filter_tag}"
        )
        c.create_text(
            w - pad, pad + int(12 * sc),
            text=telemetry, fill=FG_DIM, font=f_meta, anchor="e",
        )
        c.create_line(pad, hdr_y, w - pad, hdr_y, fill=FG_WHITE, width=1)

        # === FOOTER ===
        ftr_y = h - pad - int(36 * sc)
        c.create_line(pad, ftr_y, w - pad, ftr_y, fill=FG_GRID, width=1)

        keys_help = (
            "[ENTER] PLAY (4K/AUDIO)   [A] NUR AUDIO   [SPACE] PAUSE   [↑/↓] NAV   "
            "[9/0] VOL   [+/-] SYNC ±5ms   [O] AUSGANG   [S] SHUFFLE   [L] LOOP   "
            "[V] NUR VIDEOS   [/] SUCHE   [R] RESCAN   [X] STOP   [Q] QUIT"
        )
        c.create_text(
            pad, ftr_y + int(18 * sc),
            text=keys_help, fill=FG_DIM, font=f_small, anchor="w",
        )

        # === SPLIT GRID ===
        split_x = int(w * 0.60)
        top_y = hdr_y + int(16 * sc)
        bot_y = ftr_y - int(14 * sc)
        c.create_line(split_x, top_y, split_x, bot_y, fill=FG_GRID, width=1)

        # --- LINKS: TRACK MATRIX ---
        list_x0 = pad
        list_x1 = split_x - int(20 * sc)
        cur_y = top_y

        if self.filter_active or self.filter_query:
            cursor = "_" if self.filter_active else ""
            f_col = accent if self.filter_active else FG_WHITE
            c.create_rectangle(list_x0, cur_y, list_x1, cur_y + int(30 * sc), fill=BG_PANEL, outline=f_col)
            c.create_text(
                list_x0 + int(10 * sc), cur_y + int(15 * sc),
                text=f"FILTER > {self.filter_query}{cursor}",
                fill=f_col, font=f_row_b, anchor="w",
            )
            cur_y += int(40 * sc)

        row_h = int(34 * sc)
        max_rows = max(1, (bot_y - cur_y) // row_h)

        if self.selected_idx < self.scroll_top:
            self.scroll_top = self.selected_idx
        elif self.selected_idx >= self.scroll_top + max_rows:
            self.scroll_top = self.selected_idx - max_rows + 1

        if not self.filtered_tracks:
            c.create_text(
                list_x0 + int(10 * sc), cur_y + int(24 * sc),
                text="KEINE TRACKS GEFUNDEN ([R] RESCAN ODER [ESC] FILTER LÖSCHEN)",
                fill=FG_DIM, font=f_row, anchor="w",
            )
        else:
            visible = self.filtered_tracks[self.scroll_top : self.scroll_top + max_rows]
            for rel_i, item in enumerate(visible):
                abs_i = self.scroll_top + rel_i
                ry0 = cur_y + rel_i * row_h
                ry1 = ry0 + row_h - int(3 * sc)
                is_sel = abs_i == self.selected_idx
                is_playing = (self.play_mode != "IDLE") and (item.stem == self.playing_stem)

                if is_sel:
                    c.create_rectangle(list_x0, ry0, list_x1, ry1, fill=BG_SEL, outline=FG_WHITE, width=1)
                    c.create_rectangle(list_x0, ry0, list_x0 + int(5 * sc), ry1, fill=accent, outline="")
                elif is_playing:
                    c.create_rectangle(list_x0, ry0, list_x1, ry1, fill=BG_PANEL, outline=accent, width=1)

                # Badge ([4K], [HD], [AUD])
                bx0 = list_x0 + int(14 * sc)
                bx1 = bx0 + int(46 * sc)
                b_fill = FG_WHITE if item.badge == "4K" else (BG_PANEL if item.badge == "AUD" else FG_DIM)
                b_fg = BG_MAIN if item.badge in ("4K", "HD") else FG_DIM
                c.create_rectangle(bx0, ry0 + int(5 * sc), bx1, ry1 - int(5 * sc), fill=b_fill, outline=FG_DIM)
                c.create_text(
                    (bx0 + bx1) // 2, (ry0 + ry1) // 2,
                    text=item.badge, fill=b_fg, font=f_small,
                )

                play_marker = "▶ " if is_playing else f"{abs_i + 1:02d}  "
                max_chars = max(24, int((list_x1 - bx1 - int(90 * sc)) / max(7.0, 7.6 * sc)))
                title = item.stem if len(item.stem) <= max_chars else item.stem[: max_chars - 2] + ".."
                t_color = accent if is_playing else (FG_WHITE if is_sel else "#C5C9D1")
                c.create_text(
                    bx1 + int(14 * sc), (ry0 + ry1) // 2,
                    text=f"{play_marker}{title}",
                    fill=t_color, font=f_row_b if (is_sel or is_playing) else f_row, anchor="w",
                )

                if item.npz_path:
                    c.create_text(
                        list_x1 - int(10 * sc), (ry0 + ry1) // 2,
                        text="DNA", fill=FG_DIM, font=f_small, anchor="e",
                    )

        # --- RECHTS: BLUEPRINT & LIVE AUDIO TELEMETRIE ---
        rx0 = split_x + int(24 * sc)
        rx1 = w - pad
        rw = max(100, rx1 - rx0)

        # Wenn gerade Audio läuft, zeige das laufende Stück im Telemetrie-Panel, sonst die Auswahl
        panel_item = active_item
        if self.play_mode == "AUDIO" and self.playing_stem:
            found = next((t for t in self.all_tracks if t.stem == self.playing_stem), None)
            if found:
                panel_item = found

        if panel_item:
            pbp = self._get_blueprint(panel_item)
            p_acc = pbp["accent"]

            c.create_text(rx0, top_y + int(10 * sc), text="TRACK TELEMETRY //", fill=FG_DIM, font=f_small, anchor="w")
            c.create_text(
                rx0, top_y + int(34 * sc),
                text=panel_item.stem[:42], fill=FG_WHITE, font=f_row_b, anchor="w",
            )

            dur_val = self.duration if (self.play_mode == "AUDIO" and self.duration > 0) else pbp["duration"]
            dur_str = self._fmt_time(dur_val) if dur_val > 0 else "--:--"
            mode_info = (
                f"MASTER: {panel_item.badge}   |   DURATION: {dur_str}   |   "
                f"SCENES: {pbp['scenes'] or '-'}   |   DNA: {pbp['accent_name']}"
            )
            c.create_text(rx0, top_y + int(58 * sc), text=mode_info, fill=FG_DIM, font=f_small, anchor="w")

            # 96-Balken Konstruktivistischer Architektur-Barcode
            wf_y0 = top_y + int(88 * sc)
            wf_y1 = wf_y0 + int(170 * sc)
            wf_mid = (wf_y0 + wf_y1) // 2
            c.create_rectangle(rx0, wf_y0, rx1, wf_y1, fill=BG_PANEL, outline=FG_GRID)
            c.create_line(rx0, wf_mid, rx1, wf_mid, fill=FG_GRID, width=1)

            bars_sub = pbp["bars_sub"]
            bars_gl = pbp["bars_glitch"]
            has_bars = float(np.max(bars_sub)) > 0.01

            if has_bars:
                step_w = rw / 96.0
                half_h = (wf_y1 - wf_y0) * 0.44
                for b_i in range(96):
                    bx = rx0 + b_i * step_w + step_w * 0.2
                    bw = max(1.0, step_w * 0.62)
                    sh = float(bars_sub[b_i]) * half_h
                    gh = float(bars_gl[b_i]) * half_h
                    # Oben: Mikro-Glitch Spitzen | Unten: Sub-Bass Fundament
                    c.create_rectangle(bx, wf_mid - gh, bx + bw, wf_mid, fill=FG_WHITE, outline="")
                    c.create_rectangle(bx, wf_mid, bx + bw, wf_mid + sh, fill=FG_DIM, outline="")
            else:
                c.create_text(
                    (rx0 + rx1) // 2, wf_mid,
                    text="[NOCH KEIN .NPZ SCAN IM CACHE - AUDIO DIREKT ABSPIELBAR]",
                    fill=FG_DIM, font=f_small,
                )

            # Live Playhead & Konstruktivistisches Oszilloskop im Audio-Modus
            osc_y0 = wf_y1 + int(22 * sc)
            osc_y1 = bot_y - int(36 * sc)
            if osc_y1 - osc_y0 > int(80 * sc):
                c.create_rectangle(rx0, osc_y0, rx1, osc_y1, fill=BG_MAIN, outline=FG_GRID)
                cx = (rx0 + rx1) // 2
                cy = (osc_y0 + osc_y1) // 2
                c.create_line(rx0, cy, rx1, cy, fill=FG_GRID)
                c.create_line(cx, osc_y0, cx, osc_y1, fill=FG_GRID)

                if self.play_mode == "AUDIO" and panel_item.stem == self.playing_stem:
                    prog = (self.time_pos / dur_val) if dur_val > 0 else 0.0
                    prog = max(0.0, min(1.0, prog))
                    px = rx0 + prog * rw
                    c.create_line(px, wf_y0, px, wf_y1, fill=p_acc, width=2)

                    # Live-Geometrie aus 15-Hz Blueprint-Kurven oder präziser Puls
                    sub_v, kick_v, gl_v = 0.25, 0.0, 0.1
                    if pbp["sub_curve"] is not None:
                        idx_15 = min(len(pbp["sub_curve"]) - 1, max(0, int(self.time_pos * 15.0)))
                        sub_v = float(pbp["sub_curve"][idx_15])
                        kick_v = float(pbp["kick_curve"][idx_15])
                        gl_v = float(pbp["glitch_curve"][idx_15])

                    max_r = min(rw, osc_y1 - osc_y0) * 0.38
                    for ring in range(1, 5):
                        rr = max_r * (ring / 4.0) * (0.65 + 0.45 * sub_v + 0.15 * kick_v)
                        col = p_acc if (ring == 4 and gl_v > 0.65) else FG_WHITE
                        if ring % 2 == 0:
                            c.create_rectangle(cx - rr, cy - rr, cx + rr, cy + rr, outline=col, width=1)
                        else:
                            c.create_oval(cx - rr, cy - rr, cx + rr, cy + rr, outline=FG_DIM, width=1)

                    state_lbl = "PAUSED" if self.paused else "PLAYING AUDIO"
                    c.create_text(
                        rx0 + int(12 * sc), osc_y0 + int(16 * sc),
                        text=f"{state_lbl} // {self._fmt_time(self.time_pos)} / {dur_str}",
                        fill=p_acc, font=f_row_b, anchor="w",
                    )
                else:
                    hint = (
                        "[ENTER] STARTET 4K ZERO-COPY VIDEO"
                        if panel_item.video_path
                        else "[ENTER] STARTET DIREKTE AUDIO-WIEDERGABE"
                    )
                    c.create_text(cx, cy, text=hint, fill=FG_DIM, font=f_meta)

        c.create_text(rx0, bot_y - int(10 * sc), text=f"STATUS: {self.status_msg}", fill=FG_DIM, font=f_small, anchor="w")

    def quit_deck(self) -> None:
        self.stop_playback()
        self._save_settings()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    AimDeck().run()