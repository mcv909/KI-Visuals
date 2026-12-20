#!/usr/bin/env python3
"""
Richtet alle Wohnzimmer-Dienste ohne Bash-Heredocs direkt aus Python ein:
1. systemd User-Services: aim-deck.service (Vollbild-UI) & aim-worker.service (4K-Queue + Standby)
2. Notfall-Starter tools/launch.sh + 3 klickfertige Desktop-Icons (inkl. PCManFM quick_exec=1)
3. Deaktiviert das Bluetooth-Audio/Headset-Profil in WirePlumber (Tastatur & OBEX bleiben aktiv)
"""
import configparser
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
CACHE = ROOT / "cache"
PY_BIN = ROOT / ".venv" / "bin" / "python"
LAUNCH_SH = TOOLS / "launch.sh"
SYSTEMD_DIR = Path.home() / ".config" / "systemd" / "user"

DECK_SERVICE = f"""[Unit]
Description=AIM Constructivist Fullscreen Media Deck
After=pipewire.service

[Service]
Type=simple
WorkingDirectory={ROOT}
Environment=PYTHONUNBUFFERED=1
ExecStart={PY_BIN} {TOOLS / 'deck.py'}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
"""

WORKER_SERVICE = f"""[Unit]
Description=AIM 4K Auto-Renderer and Post-Queue Standby
After=pipewire.service

[Service]
Type=simple
WorkingDirectory={ROOT}
Environment=PYTHONUNBUFFERED=1
ExecStart={PY_BIN} {TOOLS / 'worker.py'} --res 4k --idle-minutes 15
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""

LAUNCH_SCRIPT = f"""#!/usr/bin/env bash
set -u

ROOT="{ROOT}"
PY="{PY_BIN}"
MODE="${{1:-deck}}"

export XDG_RUNTIME_DIR="/run/user/$(id -u)"
for s in "$XDG_RUNTIME_DIR"/wayland-*; do
    [[ -S "$s" && "$s" != *.lock ]] && export WAYLAND_DISPLAY="$(basename "$s")" && break
done
export WAYLAND_DISPLAY="${{WAYLAND_DISPLAY:-wayland-0}}"
export DISPLAY="${{DISPLAY:-:0}}"

rm -f "/tmp/aim_tv_asleep_$(id -u)"
command -v wlopm >/dev/null 2>&1 && wlopm --on '*' >/dev/null 2>&1 || true

case "$MODE" in
    deck)
        pkill -u "$(id -u)" -x mpv 2>/dev/null || true
        systemctl --user restart aim-deck.service
        ;;
    videos)
        systemctl --user stop aim-deck.service 2>/dev/null || true
        pkill -u "$(id -u)" -f "tools/deck.py" 2>/dev/null || true
        pkill -u "$(id -u)" -x mpv 2>/dev/null || true
        "$PY" "$ROOT/tools/play.py" --shuffle --loop --bg
        ;;
    desktop|stop)
        systemctl --user stop aim-deck.service 2>/dev/null || true
        pkill -u "$(id -u)" -f "tools/deck.py" 2>/dev/null || true
        pkill -u "$(id -u)" -x mpv 2>/dev/null || true
        ;;
    *)
        echo "Nutzung: $0 {{deck|videos|desktop}}"
        exit 1
        ;;
esac
"""

WIREPLUMBER_NO_BT_AUDIO = """wireplumber.profiles = {
  main = {
    monitor.bluez = disabled
    monitor.bluez-midi = disabled
  }
}
"""


def detect_desktop_dir() -> Path:
    try:
        out = subprocess.check_output(["xdg-user-dir", "DESKTOP"], text=True).strip()
        if out and Path(out).exists():
            return Path(out)
    except Exception:
        pass
    for name in ("Desktop", "Schreibtisch"):
        p = Path.home() / name
        if p.exists():
            return p
    fallback = Path.home() / "Desktop"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def enable_pcmanfm_quick_exec() -> None:
    conf_path = Path.home() / ".config" / "libfm" / "libfm.conf"
    conf_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = configparser.ConfigParser()
    if conf_path.exists():
        cfg.read(conf_path, encoding="utf-8")
    if not cfg.has_section("config"):
        cfg.add_section("config")
    cfg.set("config", "quick_exec", "1")
    with conf_path.open("w", encoding="utf-8") as f:
        cfg.write(f, space_around_delimiters=False)


def main() -> None:
    worker_code = (TOOLS / "worker.py").read_text(encoding="utf-8")
    if "render_status.txt" not in worker_code:
        print("[HINWEIS] tools/worker.py scheint noch auf dem älteren Stand ohne render_status.txt zu sein!")

    # 1. Alte Autostart-/Fremd-Units bereinigen, damit nichts doppelt startet
    old_autostart = Path.home() / ".config" / "autostart" / "aim-deck.desktop"
    old_autostart.unlink(missing_ok=True)

    SYSTEMD_DIR.mkdir(parents=True, exist_ok=True)
    legacy_worker = SYSTEMD_DIR / "worker.service"
    if legacy_worker.exists():
        subprocess.run(["systemctl", "--user", "disable", "--now", "worker.service"], check=False)
        legacy_worker.unlink(missing_ok=True)
        print("[CLEANUP] Alte worker.service entfernt.")

    # 2. systemd Services schreiben
    (SYSTEMD_DIR / "aim-deck.service").write_text(DECK_SERVICE, encoding="utf-8")
    (SYSTEMD_DIR / "aim-worker.service").write_text(WORKER_SERVICE, encoding="utf-8")
    print("[OK] systemd-Units geschrieben: aim-deck.service & aim-worker.service")

    # 3. Notfall-Skript & 3 Desktop-Icons anlegen
    LAUNCH_SH.write_text(LAUNCH_SCRIPT, encoding="utf-8")
    LAUNCH_SH.chmod(0o755)

    desktop = detect_desktop_dir()
    shortcuts = [
        (
            "AIM-Mediacenter.desktop",
            "AIM Mediacenter",
            "Startet oder resetet das Vollbild-Mediacenter",
            f"{LAUNCH_SH} deck",
            "multimedia-video-player",
        ),
        (
            "AIM-4K-Direkt.desktop",
            "AIM 4K Direkt-Play",
            "Notfall-Start: Spielt sofort alle fertigen 4K-Videos im Shuffle",
            f"{LAUNCH_SH} videos",
            "media-playback-start",
        ),
        (
            "AIM-Desktop-Frei.desktop",
            "AIM Beenden (Desktop)",
            "Stoppt Player und gibt den Desktop frei",
            f"{LAUNCH_SH} desktop",
            "process-stop",
        ),
        (
         "AIM-Render-Plus10.desktop",
         "AIM Render +10",
         "Gibt die nächsten 10 Tracks zum 4K-Rendern frei",
         f"{PY_BIN} {TOOLS / 'batch.py'} add 10 --toast",
         "system-run",
        ),
        (
         "AIM-Render-Stop.desktop",
         "AIM Render Stop",
         "Stoppt den aktuellen Render-Batch und setzt das Kontingent auf 0",
         f"{PY_BIN} {TOOLS / 'batch.py'} stop --toast",
         "media-playback-stop",
        ),
    ]
    for fname, title, comment, cmd, icon in shortcuts:
        target = desktop / fname
        target.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={title}\n"
            f"Comment={comment}\n"
            f"Exec={cmd}\n"
            f"Icon={icon}\n"
            "Terminal=false\n"
            "Categories=AudioVideo;Player;\n",
            encoding="utf-8",
        )
        target.chmod(0o755)
    enable_pcmanfm_quick_exec()
    print(f"[OK] 5 Desktop-Icons in {desktop} + tools/launch.sh eingerichtet.")

    # 4. Bluetooth-Headset-Profil deaktivieren
    wp_dir = Path.home() / ".config" / "wireplumber" / "wireplumber.conf.d"
    wp_dir.mkdir(parents=True, exist_ok=True)
    (wp_dir / "90-disable-bt-audio.conf").write_text(WIREPLUMBER_NO_BT_AUDIO, encoding="utf-8")
    subprocess.run(["systemctl", "--user", "restart", "wireplumber", "obex"], check=False)
    print("[OK] Bluetooth-Audio/Headset-Profil deaktiviert (HID-Tastatur & OBEX aktiv).")

    # 5. Dienste aktivieren, frisch durchstarten & Status prüfen
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(
        ["systemctl", "--user", "enable", "aim-worker.service", "aim-deck.service"],
        check=True,
    )
    subprocess.run(
        ["systemctl", "--user", "restart", "aim-worker.service", "aim-deck.service"],
        check=True,
    )
    time.sleep(2.5)

    for unit in ("aim-deck.service", "aim-worker.service"):
        res = subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            stdout=subprocess.PIPE,
            text=True,
            check=False,
        )
        print(f"[STATUS] {unit}: {res.stdout.strip()}")

    status_txt = CACHE / "render_status.txt"
    if status_txt.exists():
        print("\n=== AKTUELLER RENDER-STATUS ===")
        print(status_txt.read_text(encoding="utf-8").strip())


if __name__ == "__main__":
    main()