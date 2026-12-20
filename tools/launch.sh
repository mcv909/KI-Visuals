#!/usr/bin/env bash
set -u

ROOT="/home/marc/KI-Visuals"
PY="/home/marc/KI-Visuals/.venv/bin/python"
MODE="${1:-deck}"

export XDG_RUNTIME_DIR="/run/user/$(id -u)"
for s in "$XDG_RUNTIME_DIR"/wayland-*; do
    [[ -S "$s" && "$s" != *.lock ]] && export WAYLAND_DISPLAY="$(basename "$s")" && break
done
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
export DISPLAY="${DISPLAY:-:0}"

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
        echo "Nutzung: $0 {deck|videos|desktop}"
        exit 1
        ;;
esac
