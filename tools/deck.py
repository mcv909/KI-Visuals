#!/usr/bin/env python3
"""
AIM // DECK - Konstruktivistischer 4K-Vollbild-Mediaplayer (Tastatursteuerung).
Fixes: Wayland/labwc Post-Map Fullscreen, zentriertes 10-Slot-Karussell,
doppelte ESC/Backspace-Rückkehr aus 4K-Videos, Boot-Display-Wait & USB-Import [U].
"""
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from batch import add_priority, add_quota, read_summary, stop_all

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from telemetry import read_telemetry
RENDERS = ROOT / "renders"
INBOX = ROOT / "music" / "inbox"
LIBRARY = ROOT / "music" / "library"
CACHE = ROOT / "cache"

SETTINGS_PATH = CACHE / "deck_settings.json"
MPV_INPUT_CONF = CACHE / "mpv_deck_input.conf"
IPC_SOCK = Path(f"/tmp/aim_deck_mpv_{os.getuid()}.sock")
ACTIVITY_FILE = Path(f"/tmp/aim_last_activity_{os.getuid()}")
ASLEEP_FLAG = Path(f"/tmp/aim_tv_asleep_{os.getuid()}")

AUDIO_EXTS = {".flac", ".wav", ".mp3", ".ogg", ".m4a", ".aac", ".opus"}
USB_KEYWORDS = ("codec", "uca222", "uca202", "pcm2902", "burr-brown", "usb")

BG_MAIN = "#050505"
BG_PANEL = "#0B0C0E"
BG_SEL = "#17191E"
FG_WHITE = "#F2F4F8"
FG_DIM = "#7A808A"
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
PLAYPAUSE cycle pause
PAUSE cycle pause
ENTER playlist-next
KP_ENTER playlist-next
n playlist-next
PGDWN playlist-next
NEXT playlist-next
p playlist-prev
PGUP playlist-prev
PREV playlist-prev
LEFT seek -10
RIGHT seek 10
Shift+LEFT seek -30
Shift+RIGHT seek 30
UP add volume 5 ; show-text "VOL: ${volume}%" 1200
DOWN add volume -5 ; show-text "VOL: ${volume}%" 1200
0 add volume 5 ; show-text "VOL: ${volume}%" 1200
9 add volume -5 ; show-text "VOL: ${volume}%" 1200
VOLUME_UP add volume 5 ; show-text "VOL: ${volume}%" 1200
VOLUME_DOWN add volume -5 ; show-text "VOL: ${volume}%" 1200
m cycle mute ; show-text "MUTE: ${mute}" 1200
MUTE cycle mute ; show-text "MUTE: ${mute}" 1200
+ add audio-delay 0.005 ; show-text "SYNC: ${audio-delay}" 1400
= add audio-delay 0.005 ; show-text "SYNC: ${audio-delay}" 1400
- add audio-delay -0.005 ; show-text "SYNC: ${audio-delay}" 1400
i show-text "${playlist-pos-1}/${playlist-count} // ${media-title}\\n${time-pos} / ${duration}   |   VOL: ${volume}%   |   SYNC: ${audio-delay}" 2500
TAB show-text "${playlist-pos-1}/${playlist-count} // ${media-title}\\n${time-pos} / ${duration}   |   VOL: ${volume}%   |   SYNC: ${audio-delay}" 2500
ESC quit
BS quit
b quit
q quit
MENU quit
HOMEPAGE quit
"""


def wait_for_display_env(timeout_sec: float = 25.0) -> dict[str, str]:
    """Wartet beim Systemstart, bis Wayland und Xwayland bereitstehen."""
    runtime_dir = Path(f"/run/user/{os.getuid()}")
    deadline = time.time() + timeout_sec

    while time.time() < deadline:
        if runtime_dir.exists():
            os.environ.setdefault("XDG_RUNTIME_DIR", str(runtime_dir))
            w_socks = sorted(
                p.name for p in runtime_dir.glob("wayland-*") if not p.name.endswith(".lock")
            )
            if w_socks:
                os.environ.setdefault("WAYLAND_DISPLAY", w_socks[0])

        x_socks = sorted(Path("/tmp/.X11-unix").glob("X*"))
        if x_socks:
            disp_num = "0" if Path("/tmp/.X11-unix/X0").exists() else x_socks[0].name[1:]
            os.environ.setdefault("DISPLAY", f":{disp_num}")

        if "WAYLAND_DISPLAY" in os.environ and "DISPLAY" in os.environ:
            break
        time.sleep(0.5)

    os.environ.setdefault("DISPLAY", ":0")
    return os.environ.copy()


def touch_activity(env: dict[str, str], wake_tv: bool = True) -> None:
    try:
        ACTIVITY_FILE.touch()
    except OSError:
        pass
    if wake_tv and ASLEEP_FLAG.exists():
        ASLEEP_FLAG.unlink(missing_ok=True)
        subprocess.Popen(
            ["wlopm", "--on", "*"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


@dataclass
class TrackItem:
    stem: str
    audio_path: Path | None
    video_path: Path | None
    badge: str
    npz_path: Path | None
    json_path: Path | None


def list_mpv_audio_devices(env: dict[str, str]) -> list[tuple[str, str]]:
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
                devices.append((dev_id, desc[:34] if desc else dev_id))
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
        self.env = wait_for_display_env()
        touch_activity(self.env, wake_tv=False)

        try:
            import tkinter as tk
        except ImportError:
            print("Tkinter fehlt: sudo apt install -y python3-tk")
            sys.exit(1)
        self.tk = tk

        import numpy as np
        self.np = np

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
        self.loop_mode: str = str(self.settings.get("loop_mode", "ALL"))
        self.videos_only: bool = bool(self.settings.get("videos_only", False))

        self.all_tracks: list[TrackItem] = []
        self.filtered_tracks: list[TrackItem] = []
        self.blueprint_cache: dict[str, dict] = {}
        self.selected_idx: int = 0
        self.scroll_top: int = 0
        self.known_full_videos: int = -1
        self.last_auto_scan: float = 0.0

        self.filter_active: bool = False
        self.filter_query: str = ""

        self.proc: subprocess.Popen | None = None
        self.play_mode: str = "IDLE"
        self.active_playlist: list[TrackItem] = []
        self.playing_stem: str = ""
        self.time_pos: float = 0.0
        self.duration: float = 0.0
        self.paused: bool = False
        self.last_ipc_sync: float = 0.0
        self.status_msg: str = "READY"
        self.worker_summary: str = read_summary()
        self.last_summary_poll: float = 0.0
        self.live_telem: dict = read_telemetry()
        self.last_telem_poll: float = 0.0

        self.root = tk.Tk()
        self.root.title("AIM // DECK")
        self.root.configure(bg=BG_MAIN)
        self.root.config(cursor="none")

        sw = max(1024, self.root.winfo_screenwidth())
        sh = max(600, self.root.winfo_screenheight())
        self.width = sw
        self.height = sh
        self.root.geometry(f"{sw}x{sh}+0+0")

        self.canvas = tk.Canvas(self.root, bg=BG_MAIN, highlightthickness=0, bd=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)

        self.canvas.bind("<Configure>", self._on_resize)
        self.root.bind("<KeyPress>", self._on_key)
        self.root.bind("<F11>", lambda _e: self._enter_fullscreen())
        self.root.protocol("WM_DELETE_WINDOW", self.quit_deck)

        # Erst Fenster mappen, danach Fullscreen anfordern -> verhindert labwc/Xwayland-Versatz
        self.root.update_idletasks()
        self.root.after(200, self._enter_fullscreen)

        self.rescan_library()
        self._tick()

    def _enter_fullscreen(self) -> None:
        self.root.attributes("-fullscreen", True)
        self.root.lift()
        self.root.focus_force()
        self._draw()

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

    def _count_finished_videos(self) -> int:
        if not RENDERS.exists():
            return 0
        return sum(
            1 for p in RENDERS.glob("*_FULL.mp4")
            if not p.name.endswith(".part.mp4") and (time.time() - p.stat().st_mtime >= 5.0)
        )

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
                if time.time() - p.stat().st_mtime < 5.0:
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

        prev_stem = self.filtered_tracks[self.selected_idx].stem if self.filtered_tracks else ""
        self.all_tracks = items
        self.known_full_videos = self._count_finished_videos()
        self._apply_filter(preserve_stem=prev_stem)
        n_4k = sum(1 for t in items if t.badge == "4K")
        self.status_msg = f"BIBLIOTHEK: {len(items)} TRACKS ({n_4k}x 4K MASTER)"

    def import_usb_tracks(self) -> None:
        """Kopiert neue Audiodateien von angesteckten USB-Sticks direkt nach music/inbox."""
        user = os.environ.get("USER", "marc")
        mount_roots = [Path(f"/media/{user}"), Path(f"/run/media/{user}")]
        existing = set()
        for folder in (INBOX, LIBRARY):
            if folder.exists():
                existing.update(p.name.lower() for p in folder.iterdir() if p.is_file())

        INBOX.mkdir(parents=True, exist_ok=True)
        found_drives = 0
        copied = 0

        for m_root in mount_roots:
            if not m_root.exists():
                continue
            for drive in sorted(m_root.iterdir()):
                if not drive.is_dir():
                    continue
                found_drives += 1
                for p in sorted(drive.rglob("*")):
                    if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in AUDIO_EXTS:
                        if p.name.lower() not in existing:
                            shutil.copy2(p, INBOX / p.name)
                            existing.add(p.name.lower())
                            copied += 1

        if found_drives == 0:
            self.status_msg = "KEIN USB-STICK UNTER /media GEFUNDEN"
        elif copied == 0:
            self.status_msg = "USB GEPRÜFT: KEINE NEUEN AUDIO-TRACKS"
        else:
            self.rescan_library()
            self.status_msg = f"USB-IMPORT: {copied} NEUE TRACK(S) IN INBOX KOPIERT (RENDER QUEUE AKTIV)"

    def _apply_filter(self, preserve_stem: str = "") -> None:
        q = self.filter_query.strip().lower()
        res = self.all_tracks
        if self.videos_only:
            res = [t for t in res if t.video_path is not None]
        if q:
            res = [t for t in res if q in t.stem.lower()]
        self.filtered_tracks = res

        if preserve_stem:
            for idx, t in enumerate(self.filtered_tracks):
                if t.stem == preserve_stem:
                    self.selected_idx = idx
                    return
        if self.selected_idx >= len(self.filtered_tracks):
            self.selected_idx = max(0, len(self.filtered_tracks) - 1)

    def _select_stem(self, stem: str) -> None:
        if not stem:
            return
        for idx, item in enumerate(self.filtered_tracks):
            if item.stem == stem:
                self.selected_idx = idx
                break

    def _get_blueprint(self, item: TrackItem) -> dict:
        if item.stem in self.blueprint_cache:
            return self.blueprint_cache[item.stem]

        np = self.np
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
                    sub = z["sub_pressure"].astype(np.float32)
                    kick = z["kick_gate"].astype(np.float32)
                    glitch = z["micro_glitch"].astype(np.float32)
                    n = len(sub)
                    if n >= 96:
                        edges = np.linspace(0, n, 97, dtype=np.int32)
                        info["bars_sub"] = np.array(
                            [np.mean(sub[edges[i] : edges[i + 1]]) for i in range(96)], dtype=np.float32
                        )
                        info["bars_glitch"] = np.array(
                            [np.max(glitch[edges[i] : edges[i + 1]]) for i in range(96)], dtype=np.float32
                        )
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
        sock.settimeout(0.03)
        try:
            sock.connect(str(IPC_SOCK))
            sock.sendall((json.dumps({"command": command}) + "\n").encode("utf-8"))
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

    def stop_playback(self, focus_deck: bool = True) -> None:
        last_stem = self.playing_stem
        if self.proc is not None and self.proc.poll() is None:
            self._ipc_request(["quit"])
            try:
                self.proc.wait(timeout=0.6)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
        self.proc = None
        IPC_SOCK.unlink(missing_ok=True)
        self.play_mode = "IDLE"
        self.playing_stem = ""
        self.paused = False
        if last_stem:
            self._select_stem(last_stem)
        if focus_deck:
            self.root.lift()
            self.root.focus_force()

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

        self.stop_playback(focus_deck=False)
        # Verwaiste externe mpv-Prozesse beenden, damit kein alter Player den TV blockiert
        subprocess.run(["pkill", "-u", str(os.getuid()), "-x", "mpv"], check=False)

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
                "--no-input-default-bindings",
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
            self.status_msg = f"4K VIDEO AKTIV // {chosen.stem}"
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
        if event.width > 300 and event.height > 300:
            self.width = event.width
            self.height = event.height
            self._draw()

    def _on_key(self, event) -> None:
        was_asleep = ASLEEP_FLAG.exists()
        touch_activity(self.env, wake_tv=True)
        if was_asleep:
            self.status_msg = "TV AUFGEWECKT"
            self._draw()
            return
        key = event.keysym
        ch = event.char

        # 1) Falls Wayland den Tastaturfokus während eines 4K-Videos auf dem Deck belässt:
        #    exakt identische Steuerung per IPC + sofortige Rückkehr ins Mediacenter bei ESC/Backspace!
        if self.play_mode == "VIDEO":
            if key in ("Escape", "BackSpace") or ch in ("b", "q", "x"):
                self.stop_playback(focus_deck=True)
                self.status_msg = "TRACK-AUSWAHL"
                self._draw()
            elif key in ("Return", "KP_Enter", "Next") or ch == "n":
                self._ipc_request(["playlist-next"])
            elif key == "Prior" or ch == "p":
                self._ipc_request(["playlist-prev"])
            elif key == "space":
                self._ipc_request(["cycle", "pause"])
            elif key == "Left":
                self._ipc_request(["seek", -10, "relative"])
            elif key == "Right":
                self._ipc_request(["seek", 10, "relative"])
            elif key == "Up" or ch == "0":
                self._adjust_volume(5)
            elif key == "Down" or ch == "9":
                self._adjust_volume(-5)
            elif ch in ("+", "="):
                self._adjust_delay(0.005)
            elif ch == "-":
                self._adjust_delay(-0.005)
            return

        # 2) Textsuche im Mediacenter
        if self.filter_active:
            if key == "Escape":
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

        # 3) Reguläre Navigation im Mediacenter
        n = len(self.filtered_tracks)
        if key in ("Up", "k") and n > 0:
            self.selected_idx = (self.selected_idx - 1) % n
        elif key in ("Down", "j") and n > 0:
            self.selected_idx = (self.selected_idx + 1) % n
        elif key == "Prior" and n > 0:
            self.selected_idx = max(0, self.selected_idx - 8)
        elif key == "Next" and n > 0:
            self.selected_idx = min(n - 1, self.selected_idx + 8)
        elif key == "Home" and n > 0:
            self.selected_idx = 0
        elif key == "End" and n > 0:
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
        elif ch == "x" or key in ("Escape", "BackSpace"):
            if self.filter_query:
                self.filter_query = ""
                self._apply_filter()
            elif self.play_mode != "IDLE":
                self.stop_playback(focus_deck=True)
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
        elif ch == "b":
            q = add_quota(10)
            self.worker_summary = read_summary()
            self.status_msg = f"BATCH +10 GESTARTET ({q} TRACKS FREIGEGEBEN)"
        elif ch == "B":
            stop_all()
            self.worker_summary = read_summary()
            self.status_msg = "RENDER-BATCH GESTOPPT (KONTINGENT = 0)"
        elif ch == "1" and n > 0:
            chosen = self.filtered_tracks[self.selected_idx]
            if chosen.video_path is not None:
                self.status_msg = f"SCHON ALS {chosen.badge} VORHANDEN: {chosen.stem[:26]}"
            else:
                q = add_priority(chosen.stem)
                self.worker_summary = read_summary()
                self.status_msg = f"TRACK EINGEREIHT ({q} AKTIV): {chosen.stem[:28]}"
        elif ch == "z":
            ASLEEP_FLAG.touch()
            subprocess.Popen(
                ["wlopm", "--off", "*"],
                env=self.env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.status_msg = "TV STANDBY AKTIV (BELIEBIGE TASTE WECKT AUF)"        
        elif ch == "u":
            self.import_usb_tracks()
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
                self.stop_playback(focus_deck=True)
                self._save_settings()
                self.status_msg = "TRACK-AUSWAHL"
            elif self.play_mode == "VIDEO" and (now - self.last_ipc_sync > 0.6):
                self.last_ipc_sync = now
                vol = self._ipc_request(["get_property", "volume"])
                dly = self._ipc_request(["get_property", "audio-delay"])
                p_idx = self._ipc_request(["get_property", "playlist-pos"])
                if isinstance(vol, (int, float)):
                    self.volume = int(round(vol))
                if isinstance(dly, (int, float)):
                    self.audio_delay = round(float(dly), 3)
                if isinstance(p_idx, int) and 0 <= p_idx < len(self.active_playlist):
                    self.playing_stem = self.active_playlist[p_idx].stem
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
        else:
            # Prüfe im Leerlauf alle 10s, ob der Worker im Hintergrund ein neues 4K-Video fertiggestellt hat
            if not ASLEEP_FLAG.exists() and (now - self.last_telem_poll >= 0.35):
                self.last_telem_poll = now
                self.live_telem = read_telemetry()
            if now - self.last_summary_poll > 2.0:
                self.last_summary_poll = now
                self.worker_summary = read_summary()
            if now - self.last_auto_scan > 10.0:
                self.last_auto_scan = now
                cur_vids = self._count_finished_videos()
                if cur_vids != self.known_full_videos:
                    self.rescan_library()

        if self.play_mode != "VIDEO":
            self._draw()

        interval = 40 if self.play_mode == "AUDIO" else 220
        is_computing = self.live_telem.get("stage") not in (None, "IDLE")
        interval = 40 if self.play_mode == "AUDIO" else (320 if is_computing else 500)
        self.root.after(interval, self._tick)

    @staticmethod
    def _fmt_time(sec: float) -> str:
        s = max(0, int(sec))
        return f"{s // 60:02d}:{s % 60:02d}"

    def _draw(self) -> None:
        c = self.canvas
        c.delete("all")

        cw = c.winfo_width()
        ch_px = c.winfo_height()
        w = cw if cw > 300 else self.width
        h = ch_px if ch_px > 300 else self.height

        sc = max(0.75, min(2.0, h / 1080.0))
        pad = int(36 * sc)

        # Negative Schriftgrößen erzwingen exakte Pixelhöhen (unabhängig von falschen TV-EDID-DPI-Werten)
        f_title = ("Monospace", -max(14, int(22 * sc)), "bold")
        f_meta = ("Monospace", -max(11, int(15 * sc)))
        f_row = ("Monospace", -max(12, int(17 * sc)))
        f_row_b = ("Monospace", -max(12, int(17 * sc)), "bold")
        f_small = ("Monospace", -max(10, int(13 * sc)))

        active_item = self.filtered_tracks[self.selected_idx] if self.filtered_tracks else None
        bp = self._get_blueprint(active_item) if active_item else None
        accent = bp["accent"] if bp else ACCENT_DEFAULT

        # === HEADER ===
        hdr_y = pad + int(38 * sc)
        c.create_text(
            pad, pad + int(14 * sc),
            text="AIM // CONSTRUCTIVIST MEDIA DECK",
            fill=FG_WHITE, font=f_title, anchor="w",
        )

        _, out_label = self._audio_device_args()
        v_filter_tag = "4K/HD ONLY" if self.videos_only else "ALL MEDIA"
        telemetry = (
            f"OUT: {out_label}  |  VOL: {self.volume:3d}%  |  "
            f"SYNC: {self.audio_delay * 1000:+4.0f}ms  |  "
            f"SHUFFLE: {'ON ' if self.shuffle else 'OFF'}  |  "
            f"LOOP: {self.loop_mode:<3}  |  {v_filter_tag}"
        )
        c.create_text(w - pad, pad + int(14 * sc), text=telemetry, fill=FG_DIM, font=f_meta, anchor="e")
        c.create_line(pad, hdr_y, w - pad, hdr_y, fill=FG_WHITE, width=1)

        # === FOOTER ===
        ftr_y = h - pad - int(38 * sc)
        c.create_line(pad, ftr_y, w - pad, ftr_y, fill=FG_GRID, width=1)

        keys_help = (
            "[ENTER] PLAY  [ESC] LISTE  [B] RENDER +10  [SHIFT+B] RENDER STOP  [1] TRACK RENDERN  "
            "[Z] TV-SLEEP  [9/0] VOL  [+/-] SYNC  [V] 4K-FILTER  [U] USB  [Q] DESKTOP"
        )
        c.create_text(pad, ftr_y + int(19 * sc), text=keys_help, fill=FG_DIM, font=f_small, anchor="w")

        # === SPLIT GRID ===
        split_x = int(w * 0.58)
        top_y = hdr_y + int(18 * sc)
        bot_y = ftr_y - int(16 * sc)
        c.create_line(split_x, top_y, split_x, bot_y, fill=FG_GRID, width=1)

        # --- LINKS: ZENTRIERTES TRACK-KARUSSELL ---
        list_x0 = pad
        list_x1 = split_x - int(28 * sc)
        cur_y = top_y

        total_t = len(self.filtered_tracks)
        pos_label = f"{self.selected_idx + 1:02d} / {total_t:02d}" if total_t else "00 / 00"
        c.create_text(
            list_x0, cur_y + int(10 * sc),
            text=f"TRACK MATRIX [{pos_label}]",
            fill=FG_DIM, font=f_small, anchor="w",
        )
        cur_y += int(28 * sc)

        if self.filter_active or self.filter_query:
            cursor = "_" if self.filter_active else ""
            f_col = accent if self.filter_active else FG_WHITE
            c.create_rectangle(list_x0, cur_y, list_x1, cur_y + int(32 * sc), fill=BG_PANEL, outline=f_col)
            c.create_text(
                list_x0 + int(10 * sc), cur_y + int(16 * sc),
                text=f"FILTER: {self.filter_query}{cursor}",
                fill=f_col, font=f_row_b, anchor="w",
            )
            cur_y += int(42 * sc)

        row_h = max(28, int(42 * sc))
        avail_h = max(row_h * 4, bot_y - cur_y - int(18 * sc))
        # Maximal 10 großzügige Slots -> bleibt auf jedem 4K-TV garantiert im sichtbaren Feld
        max_rows = min(10, max(4, avail_h // row_h))

        # Zentriertes Karussell-Scrolling: Cursor bleibt in der Mitte, Liste gleitet sofort mit
        half = max_rows // 2
        max_top = max(0, total_t - max_rows)
        self.scroll_top = max(0, min(max_top, self.selected_idx - half))

        if not self.filtered_tracks:
            c.create_text(
                list_x0 + int(10 * sc), cur_y + int(24 * sc),
                text="KEINE TRACKS GEFUNDEN ([R] RESCAN ODER [V] FILTER WECHSELN)",
                fill=FG_DIM, font=f_row, anchor="w",
            )
        else:
            visible = self.filtered_tracks[self.scroll_top : self.scroll_top + max_rows]
            for rel_i, item in enumerate(visible):
                abs_i = self.scroll_top + rel_i
                ry0 = cur_y + rel_i * row_h
                ry1 = ry0 + row_h - int(4 * sc)
                is_sel = abs_i == self.selected_idx
                is_playing = (self.play_mode != "IDLE") and (item.stem == self.playing_stem)

                if is_sel:
                    c.create_rectangle(list_x0, ry0, list_x1, ry1, fill=BG_SEL, outline=FG_WHITE, width=1)
                    c.create_rectangle(list_x0, ry0, list_x0 + int(6 * sc), ry1, fill=accent, outline="")
                elif is_playing:
                    c.create_rectangle(list_x0, ry0, list_x1, ry1, fill=BG_PANEL, outline=accent, width=1)

                bx0 = list_x0 + int(14 * sc)
                bx1 = bx0 + int(48 * sc)
                b_fill = FG_WHITE if item.badge == "4K" else (BG_PANEL if item.badge == "AUD" else FG_DIM)
                b_fg = BG_MAIN if item.badge in ("4K", "HD") else FG_DIM
                c.create_rectangle(bx0, ry0 + int(6 * sc), bx1, ry1 - int(6 * sc), fill=b_fill, outline=FG_DIM)
                c.create_text((bx0 + bx1) // 2, (ry0 + ry1) // 2, text=item.badge, fill=b_fg, font=f_small)

                play_marker = "▶ " if is_playing else f"{abs_i + 1:02d}  "
                max_chars = max(22, int((list_x1 - bx1 - int(80 * sc)) / max(8.0, 10.2 * sc)))
                title = item.stem if len(item.stem) <= max_chars else item.stem[: max_chars - 2] + ".."
                t_color = accent if is_playing else (FG_WHITE if is_sel else "#C5C9D1")
                c.create_text(
                    bx1 + int(14 * sc), (ry0 + ry1) // 2,
                    text=f"{play_marker}{title}",
                    fill=t_color, font=f_row_b if (is_sel or is_playing) else f_row, anchor="w",
                )

                if item.npz_path:
                    c.create_text(list_x1 - int(10 * sc), (ry0 + ry1) // 2, text="DNA", fill=FG_DIM, font=f_small, anchor="e")

            # Optischer Scrollbalken rechts neben der Liste
            if total_t > max_rows:
                sb_x = list_x1 + int(10 * sc)
                sb_y0 = cur_y
                sb_h = max_rows * row_h - int(4 * sc)
                c.create_line(sb_x, sb_y0, sb_x, sb_y0 + sb_h, fill=FG_GRID, width=2)
                thumb_h = max(int(18 * sc), int(sb_h * (max_rows / total_t)))
                thumb_y = sb_y0 + int((sb_h - thumb_h) * (self.scroll_top / max(1, max_top)))
                c.create_rectangle(sb_x - 2, thumb_y, sb_x + 3, thumb_y + thumb_h, fill=accent, outline="")

        # --- RECHTS: BLUEPRINT & LIVE AUDIO TELEMETRIE ---
        rx0 = split_x + int(24 * sc)
        rx1 = w - pad
        rw = max(100, rx1 - rx0)

        panel_item = active_item
        if self.play_mode == "AUDIO" and self.playing_stem:
            found = next((t for t in self.all_tracks if t.stem == self.playing_stem), None)
            if found:
                panel_item = found

        if panel_item:
            pbp = self._get_blueprint(panel_item)
            p_acc = pbp["accent"]

            c.create_text(rx0, top_y + int(10 * sc), text="TRACK TELEMETRY //", fill=FG_DIM, font=f_small, anchor="w")
            c.create_text(rx0, top_y + int(36 * sc), text=panel_item.stem[:40], fill=FG_WHITE, font=f_row_b, anchor="w")

            dur_val = self.duration if (self.play_mode == "AUDIO" and self.duration > 0) else pbp["duration"]
            dur_str = self._fmt_time(dur_val) if dur_val > 0 else "--:--"
            mode_info = (
                f"MASTER: {panel_item.badge}   |   DURATION: {dur_str}   |   "
                f"SCENES: {pbp['scenes'] or '-'}   |   DNA: {pbp['accent_name']}"
            )
            c.create_text(rx0, top_y + int(62 * sc), text=mode_info, fill=FG_DIM, font=f_small, anchor="w")

            wf_y0 = top_y + int(90 * sc)
            wf_y1 = wf_y0 + int(155 * sc)
            wf_mid = (wf_y0 + wf_y1) // 2
            c.create_rectangle(rx0, wf_y0, rx1, wf_y1, fill=BG_PANEL, outline=FG_GRID)
            c.create_line(rx0, wf_mid, rx1, wf_mid, fill=FG_GRID, width=1)

            bars_sub = pbp["bars_sub"]
            bars_gl = pbp["bars_glitch"]
            if float(self.np.max(bars_sub)) > 0.01:
                step_w = rw / 96.0
                half_h = (wf_y1 - wf_y0) * 0.44
                for b_i in range(96):
                    bx = rx0 + b_i * step_w + step_w * 0.2
                    bw = max(1.0, step_w * 0.62)
                    sh = float(bars_sub[b_i]) * half_h
                    gh = float(bars_gl[b_i]) * half_h
                    c.create_rectangle(bx, wf_mid - gh, bx + bw, wf_mid, fill=FG_WHITE, outline="")
                    c.create_rectangle(bx, wf_mid, bx + bw, wf_mid + sh, fill=FG_DIM, outline="")
            else:
                c.create_text(
                    (rx0 + rx1) // 2, wf_mid,
                    text="[NOCH KEIN .NPZ IM CACHE - AUDIO DIREKT SPIELBAR]",
                    fill=FG_DIM, font=f_small,
                )

            osc_y0 = wf_y1 + int(20 * sc)
            osc_y1 = bot_y - int(54 * sc)
            if osc_y1 - osc_y0 > int(70 * sc):
                c.create_rectangle(rx0, osc_y0, rx1, osc_y1, fill=BG_MAIN, outline=FG_GRID)
                if self.play_mode == "AUDIO" and panel_item.stem == self.playing_stem:
                    cx = (rx0 + rx1) // 2
                    cy = (osc_y0 + osc_y1) // 2
                    c.create_line(rx0, cy, rx1, cy, fill=FG_GRID)
                    c.create_line(cx, osc_y0, cx, osc_y1, fill=FG_GRID)

                    prog = max(0.0, min(1.0, (self.time_pos / dur_val) if dur_val > 0 else 0.0))
                    px = rx0 + prog * rw
                    c.create_line(px, wf_y0, px, wf_y1, fill=p_acc, width=2)

                    sub_v, kick_v, gl_v = 0.25, 0.0, 0.1
                    if pbp["sub_curve"] is not None:
                        idx_15 = min(len(pbp["sub_curve"]) - 1, max(0, int(self.time_pos * 15.0)))
                        sub_v = float(pbp["sub_curve"][idx_15])
                        kick_v = float(pbp["kick_curve"][idx_15])
                        gl_v = float(pbp["glitch_curve"][idx_15])

                    max_r = min(rw, osc_y1 - osc_y0) * 0.36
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
                    self._draw_compute_console(c, rx0, osc_y0, rx1, osc_y1, sc, panel_item, p_acc)

                    state_lbl = "PAUSED" if self.paused else "PLAYING AUDIO"
                    c.create_text(
                        rx0 + int(12 * sc), osc_y0 + int(16 * sc),
                        text=f"{state_lbl} // {self._fmt_time(self.time_pos)} / {dur_str}",
                        fill=p_acc, font=f_row_b, anchor="w",
                    )
                else:
                    hint = (
                        "[ENTER] STARTET 4K VIDEO  |  IM VIDEO: [ESC] ZURÜCK ZUR LISTE"
                        if panel_item.video_path
                        else "[ENTER] STARTET AUDIO  |  4K-RENDER LÄUFT AUTOMATISCH IM HINTERGRUND"
                    )
                    c.create_text(cx, cy, text=hint, fill=FG_DIM, font=f_small)

        c.create_text(rx0, bot_y - int(30 * sc), text=self.worker_summary, fill=accent, font=f_small, anchor="w")
        c.create_text(rx0, bot_y - int(10 * sc), text=f"STATUS: {self.status_msg}", fill=FG_DIM, font=f_small, anchor="w")

    def _draw_compute_console(
        self, c, x0: int, y0: int, x1: int, y1: int, sc: float, panel_item: TrackItem, accent: str
    ) -> None:
        pad_x = int(14 * sc)
        rw = max(120, x1 - x0 - 2 * pad_x)
        f_con = ("Monospace", -max(10, int(13 * sc)))
        f_con_b = ("Monospace", -max(10, int(13 * sc)), "bold")
        lh = max(14, int(18.5 * sc))
        max_cols = max(46, int(rw / max(6.4, 8.1 * sc)))

        t = self.live_telem or {}
        stage = str(t.get("stage", "IDLE"))
        logs: list[str] = list(t.get("logs", []))
        is_active = stage not in ("", "IDLE")

        # Dezenter Status-Streifen links am Kastenrand
        bar_col = "#B8FF1A" if is_active else FG_GRID
        c.create_rectangle(x0, y0, x0 + max(2, int(4 * sc)), y1, fill=bar_col, outline="")

        tx = x0 + pad_x
        ty = y0 + int(12 * sc)
        max_y = y1 - int(10 * sc)

        def put(text: str, color: str = FG_DIM, bold: bool = False) -> None:
            nonlocal ty
            if ty + lh * 0.6 > max_y:
                return
            c.create_text(
                tx, ty,
                text=text[:max_cols],
                fill=color,
                font=f_con_b if bold else f_con,
                anchor="nw",
            )
            ty += lh

        if not is_active:
            hint = (
                "[ENTER] STARTET 4K ZERO-COPY VIDEO  |  [ESC] ZURÜCK ZUR LISTE"
                if panel_item.video_path
                else "[ENTER] STARTET AUDIO  |  [B] GIBT NÄCHSTE 10 TRACKS ZUM 4K-RENDER FREI"
            )
            put(hint, FG_WHITE, bold=True)
            ty += int(4 * sc)
            put("── PIPELINE & SILICON TELEMETRY (IDLE / /dev/shm) ──────────────────────", FG_GRID)
            put(f"NPU : Hailo-10H (PCIe Gen3 8.0 GT/s) :: resnet_v1_50_h10.hef [STANDBY]", FG_DIM)
            put(f"GPU : VideoCore VII EGL/GLES 3.1     :: procrastinatus.glsl (12 regimes)", FG_DIM)
            put(f"MEM : tmpfs /dev/shm zero-SSD bus    :: SoC temp = {t.get('temp_c', '--')}°C", FG_DIM)
            if logs:
                ty += int(6 * sc)
                put("── LETZTE PIPELINE-EREIGNISSE ──────────────────────────────────────────", FG_GRID)
                rem_slots = max(1, int((max_y - ty) // lh))
                for entry in logs[-rem_slots:]:
                    put(f"> {entry}", FG_DIM)
            return

        # === AKTIVER COMPUTE- & LINUX-PROGRESS-MODUS ===
        trk = str(t.get("track", ""))
        pct = float(t.get("pct", 0.0))
        temp_c = t.get("temp_c", "--")

        put(f"COMPUTE PIPELINE [{stage}] // {trk}", FG_WHITE, bold=True)

        bar_w = min(28, max(14, max_cols - 48))
        filled = max(0, min(bar_w, int(round((pct / 100.0) * bar_w))))
        bar_str = "#" * filled + "." * (bar_w - filled)

        if "frame" in t and stage.endswith("_MASTER"):
            put(
                f"[{bar_str}] {pct:5.1f}% | {t.get('done', 0)}/{t.get('total', 0)}f | "
                f"{t.get('rfps', 0.0):.2f}fps | ETA {t.get('eta_min', 0.0):.1f}m",
                "#B8FF1A",
                bold=True,
            )
            put(
                f"PIPE: v3d_egl({t.get('res', '4K')}) -> libx265(crf={t.get('crf', 19)}) | "
                f"t={t.get('t_sec', 0.0):.2f}s (sample={int(t.get('frame', 0)) * 735}) | {temp_c}°C",
                FG_DIM,
            )
            ty += int(4 * sc)

            env = t.get("env", {})
            s16 = t.get("spec16", [])
            put("── [01] DSP DUAL-STFT & TRANSIENT MATRIX ───────────────────────────────", accent, bold=True)
            put(
                f"FFT_32  : [{t.get('spark', '')}]  rms={env.get('rms', 0):.3f}  cent={env.get('cent', 0):.3f}",
                FG_WHITE,
            )
            if len(s16) == 16:
                r1 = " ".join(f"{v:0.2f}" for v in s16[:8])
                r2 = " ".join(f"{v:0.2f}" for v in s16[8:])
                put(f"B[00..07]: {r1}   |   B[08..15]: {r2}", FG_DIM)
            put(
                f"ENV/DIFF: sub={env.get('sub', 0):.3f}  mid={env.get('mid', 0):.3f}  "
                f"d_kick={env.get('kick', 0):.3f}  d_glitch={env.get('glitch', 0):.3f}  "
                f"ahead(+2s)={env.get('ahead', 0):.3f}",
                FG_DIM,
            )
            ty += int(3 * sc)

            npu = t.get("npu", {})
            logits_s = "  ".join(f"{v:+0.3f}" for v in npu.get("logits", [])) or "n/a"
            svd_s = " ".join(f"{v:+0.2f}" for v in npu.get("svd", [])) or "n/a"
            put(
                f"── [02] HAILO-10H RESNET-50 LOGITS -> 6D SVD (win={npu.get('win', 0)}) ──────────────────",
                accent,
                bold=True,
            )
            put(f"LOGIT[4]: [ {logits_s} ]   cos_novelty(4s)={npu.get('nov', 0):.3f}", FG_WHITE)
            put(f"SVD[1..6]: [ {svd_s} ]", FG_DIM)
            ty += int(3 * sc)

            glsl = t.get("glsl", {})
            w_str = ", ".join(f"{v:0.2f}" for v in glsl.get("weights", []))
            put("── [03] REGIME SOLVER -> V3D GLSL UNIFORMS ─────────────────────────────", accent, bold=True)
            put(f"u_scene : [{w_str}] -> {glsl.get('regime', '')}", FG_WHITE)
            put(
                f"UNIFORMS: cplx={glsl.get('cplx', 0):.2f}  asym={glsl.get('asym', 0):.3f}  "
                f"fb={glsl.get('fb', 0):.3f}  b_step={glsl.get('b_step', 0)}  "
                f"g_step={glsl.get('g_step', 0)}  inv={glsl.get('inv', 0)}",
                FG_DIM,
            )
            ty += int(4 * sc)
        else:
            # Vorbereitungs-Phasen (Audio-Scan & Hailo-10H NPU-Inferenz)
            put(f"[{bar_str}] {pct:5.1f}% | {t.get('detail', '')} | {temp_c}°C", "#B8FF1A", bold=True)
            ty += int(6 * sc)

        # Unterer Teil des Kastens: Echtzeit-Linux-Logstream aus /dev/shm
        put("── [04] PIPELINE STREAM (/dev/shm ringbuffer) ──────────────────────────", FG_GRID)
        rem_slots = max(1, int((max_y - ty) // lh))
        for entry in logs[-rem_slots:]:
            col = FG_WHITE if entry == logs[-1] else FG_DIM
            put(f"> {entry}", col)

    def quit_deck(self) -> None:
        self.stop_playback(focus_deck=False)
        self._save_settings()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    AimDeck().run()