#!/usr/bin/env python3
"""
Modul 1: Offline Track-Deconstructor (60.0 FPS Frame-Lock).
Zerlegt Tracks per ffmpeg + Dual-STFT in deterministische Steuerkurven (.npz)
für Sub-Bass-Gravitation, Mikro-Transienten, 128-Band-Spektren und 2s-Lookahead.
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from scipy import ndimage, signal
from telemetry import emit_log, update_telemetry

SR = 44100
FPS = 60
HOP = SR // FPS  # Exakt 735 Samples pro Frame (0.0 Drift bei 60 FPS)

ROOT = Path(__file__).resolve().parent.parent
INBOX = ROOT / "music" / "inbox"
LIBRARY = ROOT / "music" / "library"
CACHE = ROOT / "cache"
AUDIO_EXTS = {".flac", ".wav", ".mp3", ".ogg", ".m4a", ".aac", ".opus"}


def decode_audio_mono(path: Path) -> np.ndarray:
    """Dekodiert beliebige Audioformate via ffmpeg in ein normiertes float32-Mono-Array."""
    cmd = [
        "ffmpeg", "-v", "error",
        "-i", str(path),
        "-vn", "-ac", "1", "-ar", str(SR),
        "-f", "f32le", "-",
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ffmpeg-Dekodierung fehlgeschlagen: {err}")
    audio = np.frombuffer(proc.stdout, dtype=np.float32).copy()
    if audio.size == 0:
        raise RuntimeError(f"Keine Audiodaten in {path.name} gefunden.")
    peak = float(np.max(np.abs(audio)))
    if peak > 1e-6:
        audio /= peak
    return audio


def robust_norm(arr: np.ndarray, low_pct: float = 5.0, high_pct: float = 99.3) -> np.ndarray:
    """Skaliert Signale robust auf [0.0, 1.0], ohne dass einzelne Ausreißer die Dynamik plätten."""
    lo = float(np.percentile(arr, low_pct))
    hi = float(np.percentile(arr, high_pct))
    if hi - lo < 1e-7:
        return np.zeros_like(arr, dtype=np.float32)
    return np.clip((arr - lo) / (hi - lo), 0.0, 1.0).astype(np.float32)


def band_mean(mag: np.ndarray, freqs: np.ndarray, f_lo: float, f_hi: float) -> np.ndarray:
    mask = (freqs >= f_lo) & (freqs < f_hi)
    if not np.any(mask):
        return np.zeros(mag.shape[1], dtype=np.float32)
    return np.mean(mag[mask, :], axis=0).astype(np.float32)


def analyze_track(audio_path: Path, force: bool = False) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    out_path = CACHE / f"{audio_path.stem}.npz"
    if out_path.exists() and not force:
        print(f"[CACHE] Bereits vorhanden: {out_path.name} (--force zum Neuberechnen)")
        return out_path

    t0 = time.perf_counter()
    print(f"[1/4] Dekodiere Audio: {audio_path.name}")
    emit_log(f"dsp: ffmpeg decode f32le mono @ {SR}Hz -> {audio_path.name[:32]}")
    update_telemetry(stage="DSP_DECODE", track=audio_path.name, pct=8.0, detail="ffmpeg PCM f32le @ 44100Hz (hop=735)")
    y = decode_audio_mono(audio_path)
    n_frames = int(np.ceil(len(y) / HOP))
    padded_len = n_frames * HOP
    if len(y) < padded_len:
        y = np.pad(y, (0, padded_len - len(y)))

    duration_sec = n_frames / FPS
    print(f"[2/4] Berechne Dual-STFT ({duration_sec:.1f}s -> {n_frames} Frames @ {FPS} FPS)...")
    emit_log(f"dsp: dual-stft 4096/1024 ({n_frames} frames @ {FPS}fps)")
    update_telemetry(stage="DSP_STFT", track=audio_path.name, pct=40.0, detail=f"Dual-STFT nperseg=4096/1024 ({n_frames}f)")

    # 1) Tiefen-STFT (4096 Samples ~ 10.8 Hz Auflösung für Plastikman-Subbässe)
    freqs_deep, _, z_deep = signal.stft(
        y, fs=SR, window="hann", nperseg=4096, noverlap=4096 - HOP, boundary="zeros", padded=True
    )
    mag_deep = np.abs(z_deep[:, :n_frames]).astype(np.float32)
    del z_deep

    sub_pressure = robust_norm(ndimage.gaussian_filter1d(band_mean(mag_deep, freqs_deep, 25, 80), sigma=1.2))
    low_pulse = robust_norm(band_mean(mag_deep, freqs_deep, 80, 220))
    acid_mid = robust_norm(ndimage.gaussian_filter1d(band_mean(mag_deep, freqs_deep, 220, 1500), sigma=1.0))
    high_air = robust_norm(band_mean(mag_deep, freqs_deep, 1500, 12000))

    # Spektraler Schwerpunkt (Dunkelheit vs. metallische Schärfe)
    freq_col = freqs_deep[:, None].astype(np.float32)
    centroid_raw = np.sum(freq_col * mag_deep, axis=0) / (np.sum(mag_deep, axis=0) + 1e-7)
    spectral_centroid = robust_norm(np.log1p(centroid_raw), low_pct=5.0, high_pct=98.5)

    # 128 logarithmische Frequenzbänder (25 Hz - 14 kHz) für Hailo-10H & GLSL-Linienraster
    edges = np.geomspace(25.0, 14000.0, 129)
    spec_128 = np.zeros((n_frames, 128), dtype=np.float32)
    for b in range(128):
        mask = (freqs_deep >= edges[b]) & (freqs_deep <= edges[b + 1])
        if np.any(mask):
            spec_128[:, b] = np.mean(mag_deep[mask, :], axis=0)
        else:
            idx = int(np.argmin(np.abs(freqs_deep - 0.5 * (edges[b] + edges[b + 1]))))
            spec_128[:, b] = mag_deep[idx, :]
    spec_128 = robust_norm(np.log1p(spec_128 * 25.0), low_pct=5.0, high_pct=99.5).astype(np.float16)
    del mag_deep

    # 2) Transienten-STFT (1024 Samples ~ 23 ms für scharfe Autechre/Minimal-Klicks)
    print("[3/4] Extrahiere Mikro-Transienten & 2s-Lookahead-Spannung...")
    update_telemetry(stage="DSP_FLUX", track=audio_path.name, pct=75.0, detail="Spectral Flux + 120f (+2.0s) Lookahead")
    freqs_fast, _, z_fast = signal.stft(
        y, fs=SR, window="hann", nperseg=1024, noverlap=1024 - HOP, boundary="zeros", padded=True
    )
    mag_fast = np.log1p(np.abs(z_fast[:, :n_frames]).astype(np.float32) * 30.0)
    del z_fast

    diff_fast = np.maximum(0.0, np.diff(mag_fast, axis=1, prepend=mag_fast[:, :1]))
    kick_mask = (freqs_fast >= 30) & (freqs_fast < 140)
    glitch_mask = (freqs_fast >= 1500) & (freqs_fast < 14000)

    kick_gate = robust_norm(np.mean(diff_fast[kick_mask, :], axis=0), low_pct=50.0, high_pct=99.4)
    micro_glitch = robust_norm(np.mean(diff_fast[glitch_mask, :], axis=0), low_pct=55.0, high_pct=99.5)
    del mag_fast, diff_fast

    # Frame-genauer RMS & 2.0-Sekunden-Lookahead (120 Frames Vorauswissen)
    frames_2d = y[:padded_len].reshape(n_frames, HOP)
    rms = robust_norm(np.sqrt(np.mean(frames_2d * frames_2d, axis=1)))

    win = FPS * 2  # 120 Frames = 2.0 Sekunden
    kernel = np.ones(win, dtype=np.float32) / win
    past_avg = np.convolve(np.pad(rms, (win - 1, 0), mode="edge"), kernel, mode="valid")
    future_avg = np.convolve(np.pad(rms, (0, win - 1), mode="edge"), kernel, mode="valid")
    tension_raw = ndimage.gaussian_filter1d(np.maximum(0.0, future_avg - past_avg), sigma=12.0)
    lookahead_tension = robust_norm(tension_raw, low_pct=10.0, high_pct=99.0)

    print(f"[4/4] Speichere Blueprint: {out_path.name}")
    np.savez_compressed(
        out_path,
        track_name=audio_path.name,
        fps=np.int32(FPS),
        sr=np.int32(SR),
        n_frames=np.int32(n_frames),
        duration_sec=np.float32(duration_sec),
        rms=rms,
        sub_pressure=sub_pressure,
        low_pulse=low_pulse,
        acid_mid=acid_mid,
        high_air=high_air,
        spectral_centroid=spectral_centroid,
        kick_gate=kick_gate,
        micro_glitch=micro_glitch,
        lookahead_tension=lookahead_tension,
        spec_128=spec_128,
    )

    dt = time.perf_counter() - t0
    glitch_hits = int(np.sum(micro_glitch > 0.65))
    sub_hits = int(np.sum(kick_gate > 0.65))
    print(
        f"[OK] Fertig in {dt:.2f}s ({duration_sec / max(dt, 1e-3):.1f}x Echtzeit) | "
        f"Sub-Impulse: {sub_hits} | Mikro-Glitches: {glitch_hits} | Datei: {out_path.stat().st_size / 1048576:.1f} MB"
    )
    emit_log(f"dsp: matrix saved ({dt:.1f}s | sub={sub_hits} | glitch={glitch_hits})")
    return out_path


def find_tracks(query: str | None) -> list[Path]:
    candidates = []
    for folder in (INBOX, LIBRARY):
        if folder.exists():
            candidates.extend(
                sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTS)
            )
    if not query or query.lower() == "all":
        return candidates
    q = query.lower()
    return [p for p in candidates if q in p.name.lower()]


def main() -> None:
    parser = argparse.ArgumentParser(description="60-FPS Track-Deconstructor für Minimal/IDM")
    parser.add_argument("query", nargs="?", default=None, help="Teilname/Tracknummer (z.B. '08') oder 'all'")
    parser.add_argument("--force", action="store_true", help="Vorhandenen Cache überschreiben")
    args = parser.parse_args()

    tracks = find_tracks(args.query)
    if not tracks:
        print(f"Keine passenden Audiodateien in {INBOX} oder {LIBRARY} gefunden.")
        sys.exit(1)

    if args.query is None:
        print("Verfügbare Tracks (übergib einen Teilnamen wie '08' oder 'all'):")
        for t in tracks:
            print(f"  - {t.name}")
        return

    for track in tracks:
        analyze_track(track, force=args.force)


if __name__ == "__main__":
    main()
