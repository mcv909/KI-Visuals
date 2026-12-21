#!/usr/bin/env python3
"""
AIM // RAM-DISK TELEMETRY BUS (/dev/shm)
Verbindet Deconstructor, Hailo-10H Choreograf, 4K-Renderer und AIM // DECK
ohne SSD-Schreiblast über atomare JSON-Snapshots im Arbeitsspeicher.
"""
import json
import os
import time
from pathlib import Path

SHM_DIR = Path("/dev/shm") if Path("/dev/shm").is_dir() else Path("/tmp")
UID = os.getuid()
TELEM_FILE = SHM_DIR / f"aim_telemetry_{UID}.json"
LOG_FILE = SHM_DIR / f"aim_telemetry_log_{UID}.json"
MAX_LOGS = 12


def get_soc_temp() -> float:
    try:
        raw = Path("/sys/class/thermal/thermal_zone0/temp").read_text(encoding="utf-8").strip()
        return int(raw) / 1000.0
    except Exception:
        return 0.0


def _atomic_write_json(target: Path, payload: object) -> None:
    try:
        tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass


def emit_log(message: str) -> None:
    """Hängt eine echte Pipeline-Meldung mit Zeitstempel an den RAM-Ringpuffer an."""
    stamp = time.strftime("%H:%M:%S")
    entry = f"[{stamp}] {message}"
    logs: list[str] = []
    if LOG_FILE.exists():
        try:
            loaded = json.loads(LOG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                logs = [str(x) for x in loaded]
        except Exception:
            logs = []
    logs.append(entry)
    _atomic_write_json(LOG_FILE, logs[-MAX_LOGS:])


def update_telemetry(**kwargs) -> None:
    """Schreibt den aktuellen Berechnungs-Snapshot (Tensoren, Fortschritt, Phase) in /dev/shm."""
    kwargs["ts"] = time.time()
    kwargs.setdefault("temp_c", round(get_soc_temp(), 1))
    _atomic_write_json(TELEM_FILE, kwargs)


def read_telemetry() -> dict:
    """Liest aktuellen Snapshot + Log-Ringpuffer für das Mediacenter-UI aus."""
    data: dict = {}
    if TELEM_FILE.exists():
        try:
            loaded = json.loads(TELEM_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}

    logs: list[str] = []
    if LOG_FILE.exists():
        try:
            loaded_logs = json.loads(LOG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded_logs, list):
                logs = [str(x) for x in loaded_logs]
        except Exception:
            logs = []

    data["logs"] = logs
    return data