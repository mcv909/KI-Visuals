#!/usr/bin/env python3
"""
AIM // 4K60 AUDIO-VIDEO SYNC CALIBRATOR
Generiert eine frame-exakte 4K60-HEVC-Testschleife (90 BPM / 40 Frames pro Beat):
Symmetrische Acid-Green-Scanlines kollidieren im Zentrum mit 1-Frame-Weißblitz
synchron zu einem kombinierten 1.6kHz/3.2kHz Rim-Click + 65Hz Sub-Kick-Transient.
"""
import argparse
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "cache"
CALIB_MP4 = CACHE / "sync_calibrator_4k60.mp4"

FPS = 60
SR = 44100
SAMPLES_PER_FRAME = SR // FPS  # Exakt 735 Samples/Frame
TOTAL_FRAMES = 240             # Exakt 4.000s = 6 Schläge à 40 Frames
BEAT_FRAMES = (20, 60, 100, 140, 180, 220)


def _synthesize_audio(wav_path: Path) -> None:
    total_samples = TOTAL_FRAMES * SAMPLES_PER_FRAME
    sig = np.zeros(total_samples, dtype=np.float32)

    dur = 0.065
    n_hit = int(SR * dur)
    t = np.arange(n_hit, dtype=np.float32) / SR

    # 1) 65 Hz Sub-Kick mit kurzem Pitch-Snap (118 Hz -> 64 Hz) für Subwoofer & AVR-Weichen
    freq_t = 64.0 + 54.0 * np.exp(-t / 0.0065)
    phase = 2.0 * np.pi * np.cumsum(freq_t) / SR
    sub_kick = np.sin(phase) * np.exp(-t / 0.021)

    # 2) Messerscharfer 1.6 kHz + 3.2 kHz Rim-Click für präzises Ohr-Timing
    rim_click = (
        0.65 * np.sin(2.0 * np.pi * 1600.0 * t)
        + 0.35 * np.sin(2.0 * np.pi * 3200.0 * t)
    ) * np.exp(-t / 0.0022)

    impulse = np.tanh((0.85 * sub_kick + 0.75 * rim_click) * 1.25)
    # Minimaler 12-Sample-Anstieg (0.27ms) gegen DAC-Knacksen bei voller Transienten-Schärfe
    impulse[:12] *= np.linspace(0.0, 1.0, 12, dtype=np.float32)
    impulse *= 0.86 / max(float(np.max(np.abs(impulse))), 1e-4)

    for bf in BEAT_FRAMES:
        s0 = bf * SAMPLES_PER_FRAME
        s1 = min(total_samples, s0 + n_hit)
        sig[s0:s1] += impulse[: s1 - s0]

    sig = np.clip(sig, -0.98, 0.98)
    pcm16 = (sig * 32767.0).astype(np.int16)
    stereo = np.column_stack((pcm16, pcm16)).ravel()

    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(stereo.tobytes())


def ensure_calibrator_video(force: bool = False) -> Path:
    if CALIB_MP4.exists() and not force:
        return CALIB_MP4

    CACHE.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = CALIB_MP4.with_suffix(".part.mp4")

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        wav_path = Path(tf.name)

    try:
        _synthesize_audio(wav_path)

        # Zeichne auf 960x540 und skaliere ganzzahlig 4x per Nearest-Neighbor auf scharfes 3840x2160
        w, h = 960, 540
        cx, cy = w // 2, h // 2

        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(FPS), "-i", "-",
            "-i", str(wav_path),
            "-vf", "scale=3840:2160:flags=neighbor",
            "-c:v", "libx265", "-preset", "ultrafast", "-crf", "18",
            "-pix_fmt", "yuv420p", "-tag:v", "hvc1",
            "-c:a", "aac", "-b:a", "320k",
            "-shortest", "-movflags", "+faststart",
            str(tmp_mp4),
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        assert proc.stdin is not None

        bg = np.full((h, w, 3), (5, 5, 5), dtype=np.uint8)
        # Statisches Fadenkreuz + Frame-Skala (-12f .. +12f)
        bg[:, cx - 1 : cx + 1] = (46, 52, 62)
        bg[cy - 1 : cy + 1, 140 : w - 140] = (38, 42, 50)
        for tick in range(-12, 13, 2):
            tx = cx + tick * 16
            th = 18 if tick % 4 == 0 else 9
            bg[cy - th : cy + th, tx - 1 : tx + 1] = (75, 82, 94)
        # Äußere Rahmenmarken oben/unten am Trefferpunkt
        bg[70:102, cx - 2 : cx + 2] = (184, 255, 26)
        bg[h - 102 : h - 70, cx - 2 : cx + 2] = (184, 255, 26)

        for f in range(TOTAL_FRAMES):
            frame = bg.copy()
            # Vorzeichenbehafteter Frame-Abstand zum nächsten Schlag in [-19 .. +20]
            rel = ((f - BEAT_FRAMES[0] + 19) % 40) - 19

            if rel < 0:
                off = abs(rel) * 16
                for sx in (cx - off, cx + off):
                    if 4 <= sx < w - 4:
                        frame[96 : h - 96, sx - 2 : sx + 2] = (184, 255, 26)
                        frame[cy - 28 : cy + 28, sx - 3 : sx + 3] = (242, 248, 242)
            elif rel == 0:
                # EXAKTER TREFFER-FRAME (16.67ms): Weißer Monolith-Blitz + Acid-Green-Flanken
                frame[86 : h - 86, cx - 20 : cx + 20] = (184, 255, 26)
                frame[92 : h - 92, cx - 11 : cx + 11] = (255, 255, 255)
                frame[cy - 5 : cy + 5, 140 : w - 140] = (245, 255, 240)
            elif rel in (1, 2):
                # Kurzer dunkler Nachlauf-Impuls zur Richtungserkennung (Audio zu früh vs. zu spät)
                off = rel * 16
                col = (55, 88, 16) if rel == 1 else (28, 44, 10)
                frame[130 : h - 130, cx - off - 1 : cx - off + 1] = col
                frame[130 : h - 130, cx + off - 1 : cx + off + 1] = col

            proc.stdin.write(frame.tobytes())

        proc.stdin.close()
        ret = proc.wait()
        if ret != 0:
            tmp_mp4.unlink(missing_ok=True)
            raise RuntimeError(f"FFmpeg Kalibrator-Build fehlgeschlagen (Code {ret})")

        tmp_mp4.replace(CALIB_MP4)
        return CALIB_MP4
    finally:
        wav_path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="AIM 4K60 Sync-Kalibrator")
    parser.add_argument("--rebuild", action="store_true", help="Testvideo neu generieren")
    parser.add_argument("--play", action="store_true", help="Direkt in mpv starten")
    args = parser.parse_args()

    mp4 = ensure_calibrator_video(force=args.rebuild)
    print(f"[OK] Kalibrier-Loop bereit: {mp4}")
    if args.play:
        sys.exit(subprocess.call(["mpv", "--fs", "--loop-file=inf", str(mp4)]))


if __name__ == "__main__":
    main()