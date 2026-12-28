#!/usr/bin/env python3
"""
Modul 1 (V2): Offline Track-Deconstructor (60.0 FPS Frame-Lock + HPSS + Bar-Grid).
Zerlegt Tracks per ffmpeg, Dual-STFT und Median-HPSS in isolierte Einzelspur-Trigger
(Kick, HiHat/Snare, Synth-Click, Acid-Resonanz) sowie ein driftfreies 4/4-Taktraster.
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from scipy import ndimage, signal

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from library import CACHE, INBOX, LIBRARY, iter_audio_entries
from telemetry import emit_log, update_telemetry

SR = 44100
FPS = 60
HOP = SR // FPS  # Exakt 735 Samples pro Frame (0.0 Drift bei 60 FPS)
V2_DSP_VERSION = 2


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


def estimate_bar_grid(
    ch_kick: np.ndarray,
    ch_click: np.ndarray,
    ch_hihat: np.ndarray,
    fps: int = FPS,
) -> tuple[float, np.ndarray, np.ndarray]:
    """
    Bestimmt BPM (92..156 BPM in 0.25-BPM-Schritten) und Phasenlage des 4/4-Taktrasters
    über das Fourier-Spektrum der kombinierten Onset-Hüllkurve (driftfrei über volle Tracklänge).
    """
    n_frames = len(ch_kick)
    if n_frames < fps * 8:
        bar_idx = np.arange(n_frames, dtype=np.int32) // (fps * 2)
        bar_starts = np.arange(0, n_frames, fps * 2, dtype=np.int32)
        return 125.0, bar_idx, bar_starts

    onset = (1.00 * ch_kick + 0.55 * ch_click + 0.40 * ch_hihat).astype(np.float64)
    onset = np.maximum(0.0, onset - ndimage.uniform_filter1d(onset, size=int(fps * 0.5)))

    n_fft = 1 << int(np.ceil(np.log2(max(n_frames * 2, 4096))))
    spec = np.abs(np.fft.rfft(onset, n=n_fft))
    freqs_hz = np.fft.rfftfreq(n_fft, d=1.0 / fps)

    bpm_candidates = np.arange(94.0, 154.25, 0.25, dtype=np.float64)
    scores = np.zeros_like(bpm_candidates)

    for idx, bpm in enumerate(bpm_candidates):
        f0 = bpm / 60.0
        # Grundpuls + 8tel- & 16tel-Oberwellen + leichter Prior auf typisches Techno-Tempo (120..136)
        s_val = (
            1.00 * np.interp(f0, freqs_hz, spec)
            + 0.45 * np.interp(f0 * 2.0, freqs_hz, spec)
            + 0.22 * np.interp(f0 * 4.0, freqs_hz, spec)
            + 0.30 * np.interp(f0 * 0.5, freqs_hz, spec)
        )
        prior = 1.0 + 0.08 * np.exp(-0.5 * ((bpm - 128.0) / 14.0) ** 2)
        scores[idx] = s_val * prior

    best_bpm = float(bpm_candidates[int(np.argmax(scores))])
    frames_per_beat = (60.0 / best_bpm) * fps

    # Beat-Phase auf stärkste Kick-/Transient-Korrelation einrasten
    n_phase_steps = 48
    phase_offsets = np.linspace(0.0, frames_per_beat, n_phase_steps, endpoint=False)
    best_beat_off = 0.0
    best_phase_score = -1.0
    max_beats = int((n_frames - frames_per_beat) / frames_per_beat)

    if max_beats > 4:
        beat_nums = np.arange(max_beats, dtype=np.float64)
        for off in phase_offsets:
            idx_f = np.clip(np.round(off + beat_nums * frames_per_beat).astype(np.int32), 0, n_frames - 1)
            sc = float(np.mean(ch_kick[idx_f] + 0.35 * onset[idx_f]))
            if sc > best_phase_score:
                best_phase_score = sc
                best_beat_off = float(off)

        # Welcher der 4 Schläge ist die "Eins" (Downbeat des Bars)?
        best_bar_shift = 0
        best_downbeat_sc = -1.0
        for b_shift in range(4):
            bar_beats = beat_nums[b_shift::4]
            idx_b = np.clip(np.round(best_beat_off + bar_beats * frames_per_beat).astype(np.int32), 0, n_frames - 1)
            # Downbeats haben im Techno statistisch stärkeren Kick-Impact & Strukturwechsel
            sc_db = float(np.mean(ch_kick[idx_b] * 1.2 + onset[idx_b] * 0.4))
            if sc_db > best_downbeat_sc:
                best_downbeat_sc = sc_db
                best_bar_shift = b_shift
        bar0_frame = best_beat_off + best_bar_shift * frames_per_beat
    else:
        bar0_frame = 0.0

    frames_per_bar = frames_per_beat * 4.0
    while bar0_frame >= frames_per_bar:
        bar0_frame -= frames_per_bar

    frame_axis = np.arange(n_frames, dtype=np.float64)
    bar_index = np.maximum(0, np.floor((frame_axis - bar0_frame) / frames_per_bar + 1.0).astype(np.int32))

    n_total_bars = int(bar_index[-1]) + 1
    bar_starts_list = [0]
    for b in range(1, n_total_bars):
        bf = int(round(bar0_frame + (b - 1) * frames_per_bar))
        if 0 < bf < n_frames and bf > bar_starts_list[-1]:
            bar_starts_list.append(bf)
    bar_starts = np.array(bar_starts_list, dtype=np.int32)

    return best_bpm, bar_index, bar_starts


def analyze_track(audio_path: Path, force: bool = False) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    out_path = CACHE / f"{audio_path.stem}.npz"
    if out_path.exists() and not force:
        with np.load(out_path, allow_pickle=False) as existing:
            if "v2_dsp" in existing and "ch_kick" in existing and "bar_starts" in existing:
                print(f"[CACHE] V2-Blueprint vorhanden: {out_path.name} (--force zum Neuberechnen)")
                return out_path
        print(f"[UPGRADE] Erweitere Blueprint um V2-HPSS-Trigger & Taktraster: {out_path.name}")

    t0 = time.perf_counter()
    print(f"[1/4] Dekodiere Audio: {audio_path.name}")
    emit_log(f"dsp_v2: ffmpeg decode f32le mono @ {SR}Hz -> {audio_path.name[:30]}")
    update_telemetry(stage="DSP_DECODE", track=audio_path.name, pct=8.0, detail="ffmpeg PCM f32le @ 44100Hz (hop=735)")
    y = decode_audio_mono(audio_path)
    n_frames = int(np.ceil(len(y) / HOP))
    padded_len = n_frames * HOP
    if len(y) < padded_len:
        y = np.pad(y, (0, padded_len - len(y)))

    duration_sec = n_frames / FPS
    print(f"[2/4] Berechne Dual-STFT & 128-Band-HPSS ({duration_sec:.1f}s -> {n_frames} Frames @ {FPS} FPS)...")
    emit_log(f"dsp_v2: dual-stft + hpss ({n_frames} frames @ {FPS}fps)")
    update_telemetry(stage="DSP_STFT", track=audio_path.name, pct=38.0, detail=f"Dual-STFT + HPSS ({n_frames}f)")

    # 1) Tiefen-STFT (4096 Samples ~ 10.8 Hz Auflösung)
    freqs_deep, _, z_deep = signal.stft(
        y, fs=SR, window="hann", nperseg=4096, noverlap=4096 - HOP, boundary="zeros", padded=True
    )
    mag_deep = np.abs(z_deep[:, :n_frames]).astype(np.float32)
    del z_deep

    sub_pressure = robust_norm(ndimage.gaussian_filter1d(band_mean(mag_deep, freqs_deep, 25, 80), sigma=1.2))
    low_pulse = robust_norm(band_mean(mag_deep, freqs_deep, 80, 220))
    acid_mid = robust_norm(ndimage.gaussian_filter1d(band_mean(mag_deep, freqs_deep, 220, 1500), sigma=1.0))
    high_air = robust_norm(band_mean(mag_deep, freqs_deep, 1500, 12000))

    freq_col = freqs_deep[:, None].astype(np.float32)
    centroid_raw = np.sum(freq_col * mag_deep, axis=0) / (np.sum(mag_deep, axis=0) + 1e-7)
    spectral_centroid = robust_norm(np.log1p(centroid_raw), low_pct=5.0, high_pct=98.5)

    # 128 logarithmische Bänder (25 Hz .. 14 kHz)
    edges = np.geomspace(25.0, 14000.0, 129)
    centers = 0.5 * (edges[:-1] + edges[1:])
    spec_lin = np.zeros((n_frames, 128), dtype=np.float32)
    for b in range(128):
        mask = (freqs_deep >= edges[b]) & (freqs_deep <= edges[b + 1])
        if np.any(mask):
            spec_lin[:, b] = np.mean(mag_deep[mask, :], axis=0)
        else:
            idx = int(np.argmin(np.abs(freqs_deep - centers[b])))
            spec_lin[:, b] = mag_deep[idx, :]
    del mag_deep

    spec_128 = robust_norm(np.log1p(spec_lin * 25.0), low_pct=5.0, high_pct=99.5).astype(np.float16)

    # Schnelle Median-HPSS auf dem 128-Band-Spektrogramm (trennt Drums/Clicks von Synth-Linien)
    harm_base = ndimage.median_filter(spec_lin, size=(17, 1))
    perc_base = ndimage.median_filter(spec_lin, size=(1, 11))
    p_pow = perc_base * perc_base
    h_pow = harm_base * harm_base
    denom = p_pow + h_pow + 1e-8
    spec_perc = spec_lin * (p_pow / denom)
    spec_harm = spec_lin * (h_pow / denom)
    del harm_base, perc_base, p_pow, h_pow, denom

    b_kick = (centers >= 30.0) & (centers < 140.0)
    b_acid = (centers >= 170.0) & (centers < 3200.0)
    b_click = (centers >= 700.0) & (centers < 4500.0)
    b_hihat = (centers >= 4500.0) & (centers <= 14000.0)

    perc_kick_env = np.mean(spec_perc[:, b_kick], axis=1)
    perc_hihat_env = np.mean(spec_perc[:, b_hihat], axis=1)
    harm_mid_sustain = robust_norm(ndimage.uniform_filter1d(np.mean(spec_harm[:, b_click], axis=1), size=12))

    # Resonante Acid-/Synth-Erkennung: Harmonische Energie * Schmalband-Spitzigkeit (Crest Factor)
    acid_slice = spec_harm[:, b_acid]
    acid_mean = np.mean(acid_slice, axis=1)
    acid_peak = np.max(acid_slice, axis=1)
    acid_crest = acid_peak / (acid_mean + 1e-6)
    ch_acid_raw = acid_mean * np.clip((acid_crest - 1.4) * 0.55, 0.15, 2.5)
    ch_acid = robust_norm(ndimage.gaussian_filter1d(ch_acid_raw, sigma=1.1), low_pct=35.0, high_pct=99.2)
    del spec_lin, spec_perc, spec_harm, acid_slice

    # 2) Schnelle Transienten-STFT (1024 Samples ~ 23 ms für präzise Onsets)
    print("[3/4] Extrahiere isolierte Einzel-Trigger (Kick / HiHat / Click / Acid) & Bar-Grid...")
    update_telemetry(stage="DSP_FLUX", track=audio_path.name, pct=74.0, detail="Isolated Onsets + 4/4 Bar-Tracker")
    freqs_fast, _, z_fast = signal.stft(
        y, fs=SR, window="hann", nperseg=1024, noverlap=1024 - HOP, boundary="zeros", padded=True
    )
    mag_fast = np.log1p(np.abs(z_fast[:, :n_frames]).astype(np.float32) * 30.0)
    del z_fast

    diff_fast = np.maximum(0.0, np.diff(mag_fast, axis=1, prepend=mag_fast[:, :1]))
    f_kick_m = (freqs_fast >= 30.0) & (freqs_fast < 140.0)
    f_glitch_m = (freqs_fast >= 1500.0) & (freqs_fast < 14000.0)
    f_click_m = (freqs_fast >= 750.0) & (freqs_fast < 4300.0)
    f_hihat_m = (freqs_fast >= 4500.0) & (freqs_fast < 14500.0)

    flux_kick = np.mean(diff_fast[f_kick_m, :], axis=0)
    flux_glitch = np.mean(diff_fast[f_glitch_m, :], axis=0)
    flux_click = np.mean(diff_fast[f_click_m, :], axis=0)
    flux_hihat = np.mean(diff_fast[f_hihat_m, :], axis=0)
    del mag_fast, diff_fast

    kick_gate = robust_norm(flux_kick, low_pct=50.0, high_pct=99.4)
    micro_glitch = robust_norm(flux_glitch, low_pct=55.0, high_pct=99.5)

    # Isolierte V2-Spotlight-Kanäle mit geringem Übersprechen
    ch_kick = robust_norm(
        0.68 * robust_norm(flux_kick, 52.0, 99.4) + 0.32 * robust_norm(perc_kick_env, 40.0, 99.2),
        low_pct=35.0,
        high_pct=99.4,
    )
    ch_hihat = robust_norm(
        0.65 * robust_norm(flux_hihat, 54.0, 99.5) + 0.35 * robust_norm(perc_hihat_env, 45.0, 99.3),
        low_pct=42.0,
        high_pct=99.5,
    )
    # Trockene Synth-Clicks/Plucks: Transienten im Mittenband, gedämpft bei liegenden Flächen
    click_isolated = robust_norm(flux_click, 56.0, 99.5) * (1.0 - 0.42 * harm_mid_sustain)
    ch_click = robust_norm(click_isolated, low_pct=45.0, high_pct=99.5)

    # 3) Takt- & Bar-Raster (4/4)
    bpm, bar_index, bar_starts = estimate_bar_grid(ch_kick, ch_click, ch_hihat, fps=FPS)

    # 4) RMS & 2.0s Lookahead-Spannung
    frames_2d = y[:padded_len].reshape(n_frames, HOP)
    rms = robust_norm(np.sqrt(np.mean(frames_2d * frames_2d, axis=1)))

    win = FPS * 2
    kernel = np.ones(win, dtype=np.float32) / win
    past_avg = np.convolve(np.pad(rms, (win - 1, 0), mode="edge"), kernel, mode="valid")
    future_avg = np.convolve(np.pad(rms, (0, win - 1), mode="edge"), kernel, mode="valid")
    tension_raw = ndimage.gaussian_filter1d(np.maximum(0.0, future_avg - past_avg), sigma=12.0)
    lookahead_tension = robust_norm(tension_raw, low_pct=10.0, high_pct=99.0)

    print(f"[4/4] Speichere V2-Blueprint: {out_path.name} ({bpm:.1f} BPM | {len(bar_starts)} Bars)")
    np.savez_compressed(
        out_path,
        v2_dsp=np.int32(V2_DSP_VERSION),
        track_name=audio_path.name,
        fps=np.int32(FPS),
        sr=np.int32(SR),
        n_frames=np.int32(n_frames),
        duration_sec=np.float32(duration_sec),
        bpm=np.float32(bpm),
        bar_index=bar_index,
        bar_starts=bar_starts,
        rms=rms,
        sub_pressure=sub_pressure,
        low_pulse=low_pulse,
        acid_mid=acid_mid,
        high_air=high_air,
        spectral_centroid=spectral_centroid,
        kick_gate=kick_gate,
        micro_glitch=micro_glitch,
        ch_kick=ch_kick,
        ch_hihat=ch_hihat,
        ch_click=ch_click,
        ch_acid=ch_acid,
        lookahead_tension=lookahead_tension,
        spec_128=spec_128,
    )

    dt = time.perf_counter() - t0
    print(
        f"[OK] Fertig in {dt:.2f}s ({duration_sec / max(dt, 1e-3):.1f}x Echtzeit) | "
        f"BPM: {bpm:.1f} | Bars: {len(bar_starts)} | Datei: {out_path.stat().st_size / 1048576:.1f} MB"
    )
    emit_log(f"dsp_v2: saved ({dt:.1f}s | {bpm:.1f}bpm | {len(bar_starts)} bars)")
    return out_path


def find_tracks(query: str | None) -> list[Path]:
    entries = iter_audio_entries()
    candidates = [p for p, _alb, _rk in entries]
    if not query or query.lower() == "all":
        return candidates
    q = query.lower()
    return [p for p, _alb, rk in entries if q in p.name.lower() or q in rk.lower()]


def main() -> None:
    parser = argparse.ArgumentParser(description="V2 60-FPS Track-Deconstructor (HPSS + Bar-Grid)")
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