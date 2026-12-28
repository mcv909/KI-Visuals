#!/usr/bin/env python3
"""
Modul 2 (V2): Hailo-10H KI-Choreograf + Benannte Motiv-Registry + Bar-Spotlight-Solver.
Kombiniert alle 12 benannten V1-Klassiker mit den 6 neuen Procrastinatus-Motiven
und schaltet taktgenau (8..20 Bars) zwischen Einzelspur-Spotlight, Duo-Kopplung und Ensemble um.
"""
import argparse
import json
import sys
import time
import zlib
from pathlib import Path

import hailo_platform as hp
import numpy as np
from scipy import ndimage, signal

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from telemetry import emit_log, update_telemetry

CACHE = ROOT / "cache"
HEF_PATH = Path("/usr/share/hailo-models/resnet_v1_50_h10.hef")
V2_CHOREO_VERSION = 2

# Rückwärtskompatible Hauptregime für Stil (2) IBPV & Legacy-Telemetrie
SCENE_NAMES = [
    "VOID_SCANNER",
    "RADIAL_MECHANICS",
    "ORTHO_MATRIX",
    "INTERFERENCE_LATTICE",
]

# Spotlight-Modi: Name, Kurzlabel, Gewichte (kick, hihat, click, acid)
SPOTLIGHT_MODES: list[tuple[str, str, tuple[float, float, float, float]]] = [
    ("ENSEMBLE", "ALL", (1.0, 1.0, 1.0, 1.0)),          # 0: Volle Mehrspur-Kopplung
    ("FOCUS_KICK", "KICK", (1.0, 0.0, 0.0, 0.0)),       # 1: Nur Kick / Sub-Impuls
    ("FOCUS_HIHAT", "HAT", (0.0, 1.0, 0.0, 0.0)),       # 2: Nur Hi-Hat / Snare-Noise
    ("FOCUS_CLICK", "CLICK", (0.0, 0.0, 1.0, 0.0)),     # 3: Nur trockene Synth-Clicks / Plucks
    ("FOCUS_ACID", "ACID", (0.0, 0.0, 0.0, 1.0)),       # 4: Nur resonante Synth-/303-Linien
    ("DUO_KICK_CLICK", "K+CLK", (1.0, 0.0, 1.0, 0.0)),  # 5: Kick-Körper + Synth-Clicks (v4/v5)
    ("DUO_KICK_HIHAT", "K+HAT", (1.0, 1.0, 0.0, 0.0)),  # 6: Kick-Scheibe + Snare/Hat-Strahlen (v2/v3)
]
SPOTLIGHT_BY_NAME = {name: idx for idx, (name, _short, _w) in enumerate(SPOTLIGHT_MODES)}

# Kompletter V2-Motiv-Katalog: 0..11 = V1-Klassiker (einzeln benannt), 12..17 = Procrastinatus V2
MOTIF_CATALOG: list[dict] = [
    # --- V1 KLASSIKER (einzeln aufgetrennt & benannt) ---
    {
        "id": 0, "name": "SEISMIC_HORIZON", "group": "V1", "legacy": (0, 0),
        "spots": [0, 1, 4], "energy": "low",
        "desc": "Seismische Horizont-Linien mit Tiefenstaffelung",
    },
    {
        "id": 1, "name": "IKEDA_COLUMNS", "group": "V1", "legacy": (0, 1),
        "spots": [2, 3, 0], "energy": "mid",
        "desc": "Vertikale Ikeda-Telemetrie-Spalten & Scan-Ticks",
    },
    {
        "id": 2, "name": "SONAR_CROSS", "group": "V1", "legacy": (0, 2),
        "spots": [1, 4, 0], "energy": "low",
        "desc": "Präzisions-Sonar-Ringe mit zentraler Oszilloskop-Achse",
    },
    {
        "id": 3, "name": "SECTOR_RINGS", "group": "V1", "legacy": (1, 0),
        "spots": [1, 6, 0], "energy": "mid",
        "desc": "Konzentrische Sektor-Ringe mit Transienten-Rastung",
    },
    {
        "id": 4, "name": "POLYGON_IRIS", "group": "V1", "legacy": (1, 1),
        "spots": [1, 0], "energy": "high",
        "desc": "4-/6-/8-eckige konstruktivistische Iris-Blende",
    },
    {
        "id": 5, "name": "OPTICAL_ENCODER", "group": "V1", "legacy": (1, 2),
        "spots": [2, 3, 6], "energy": "mid",
        "desc": "Feingliedrige optische Rotations-Encoderscheibe",
    },
    {
        "id": 6, "name": "QUADTREE_BARCODE", "group": "V1", "legacy": (2, 0),
        "spots": [0, 5], "energy": "high",
        "desc": "Rekursive Quadtree-Zellen mit Barcode-Füllung",
    },
    {
        "id": 7, "name": "BIT_REGISTER", "group": "V1", "legacy": (2, 1),
        "spots": [2, 3, 0], "energy": "mid",
        "desc": "Binäre Datenregister-Matrix auf Transienten-Takt",
    },
    {
        "id": 8, "name": "BAUHAUS_SHEAR", "group": "V1", "legacy": (2, 2),
        "spots": [0, 1, 6], "energy": "high",
        "desc": "45-Grad-geschertes konstruktivistisches Quadtree-Raster",
    },
    {
        "id": 9, "name": "KIFS_FOLD", "group": "V1", "legacy": (3, 0),
        "spots": [0, 4], "energy": "high",
        "desc": "Fraktale KIFS-Raumfaltung mit Moiré-Überlagerung",
    },
    {
        "id": 10, "name": "CIRCUIT_LABYRINTH", "group": "V1", "legacy": (3, 1),
        "spots": [3, 4, 0], "energy": "mid",
        "desc": "Orthogonales 90-Grad-Schaltkreis-Labyrinth",
    },
    {
        "id": 11, "name": "DUAL_POLE_MOIRE", "group": "V1", "legacy": (3, 2),
        "spots": [1, 4, 0], "energy": "high",
        "desc": "Zwei Sub-Bass-gekoppelte 1-Bit-Interferenzpole",
    },
    # --- V2 PROCRASTINATUS MOTIVE (Videos v1 .. v5) ---
    {
        "id": 12, "name": "DEPTH_TRAIL", "group": "V2", "legacy": (0, 0),
        "spots": [3, 2], "energy": "low",
        "desc": "v1: Helle Punkte auf Synth-Clicks gleiten in 3D-Kurve nach hinten-unten",
    },
    {
        "id": 13, "name": "CRESCENT_SOLO", "group": "V2", "legacy": (1, 0),
        "spots": [1], "energy": "mid",
        "desc": "v5-Solo: Exzentrischer Sichelring expandiert & kollabiert strikt auf Kick",
    },
    {
        "id": 14, "name": "CRESCENT_PULSE", "group": "V2", "legacy": (1, 1),
        "spots": [5, 1], "energy": "mid",
        "desc": "v5-Duo: Exzentrische Kick-Sichelringe + abtauchender 3D-Synth-Click-Schweif",
    },
    {
        "id": 15, "name": "GYRO_SPIKE", "group": "V2", "legacy": (1, 2),
        "spots": [6, 1, 2], "energy": "high",
        "desc": "v2: Gekippte 3D-Lack-Wellenscheibe mit Schärfentiefe (Kick) + Nadelbündel (Hat/Snare)",
    },
    {
        "id": 16, "name": "GYRO_SPIKE_INV", "group": "V2", "legacy": (3, 2),
        "spots": [6, 2, 1], "energy": "high",
        "desc": "v3: Invertierte Chrom-Kuppel-Scheibe mit Schärfentiefe + scharfem Strahlenbündel",
    },
    {
        "id": 17, "name": "FROST_DROPS", "group": "V2", "legacy": (2, 1),
        "spots": [5, 4, 3], "energy": "mid",
        "desc": "v4: Milchglas-Chladni-Mandala (Kick) + scharfe aufsteigende Tusche-Punkte (Acid/Pluck)",
    },
]

MOTIF_BY_NAME = {m["name"].upper(): m for m in MOTIF_CATALOG}
MOTIF_NAMES = [m["name"] for m in MOTIF_CATALOG]

ACCENT_PALETTES = [
    ("SIGNAL_RED", (1.00, 0.18, 0.07)),
    ("SODIUM_AMBER", (1.00, 0.65, 0.05)),
    ("ICE_CYAN", (0.05, 0.88, 1.00)),
    ("ACID_PHOSPHOR", (0.72, 1.00, 0.10)),
    ("PURE_MONO", (1.00, 1.00, 1.00)),
]

WIN_LEN = 120  # 2.0s Kontextfenster @ 60 FPS
WIN_HOP = 30   # 0.5s Schrittweite


def resolve_motif_name(token: str) -> dict:
    t = token.strip().upper()
    if t.isdigit():
        idx = int(t)
        if 0 <= idx < len(MOTIF_CATALOG):
            return MOTIF_CATALOG[idx]
    if t in MOTIF_BY_NAME:
        return MOTIF_BY_NAME[t]
    matches = [m for m in MOTIF_CATALOG if t in m["name"]]
    if len(matches) == 1:
        return matches[0]
    valid = ", ".join(f"{m['id']}:{m['name']}" for m in MOTIF_CATALOG)
    raise ValueError(f"Unbekanntes Motiv '{token}'. Verfügbar: {valid}")


def parse_motif_filter(spec: str | None) -> list[int]:
    """Parst 'all', 'v1', 'v2' oder eine Kommaliste aus Motiv-Namen/IDs."""
    if not spec or spec.strip().lower() == "all":
        return [m["id"] for m in MOTIF_CATALOG]
    s_low = spec.strip().lower()
    if s_low == "v1":
        return [m["id"] for m in MOTIF_CATALOG if m["group"] == "V1"]
    if s_low in ("v2", "procrastinatus", "new"):
        return [m["id"] for m in MOTIF_CATALOG if m["group"] == "V2"]

    chosen: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        m = resolve_motif_name(part)
        if m["id"] not in chosen:
            chosen.append(m["id"])
    if not chosen:
        raise ValueError(f"Keine gültigen Motive in '{spec}' gefunden.")
    return chosen


def resolve_spotlight_override(spec: str | None) -> int | None:
    if not spec or spec.strip().upper() == "AUTO":
        return None
    t = spec.strip().upper()
    if t.isdigit():
        idx = int(t)
        if 0 <= idx < len(SPOTLIGHT_MODES):
            return idx
    if t in SPOTLIGHT_BY_NAME:
        return SPOTLIGHT_BY_NAME[t]
    for idx, (name, short, _w) in enumerate(SPOTLIGHT_MODES):
        if t == short.upper() or t in name:
            return idx
    valid = ", ".join(f"{i}:{n}" for i, (n, _s, _w) in enumerate(SPOTLIGHT_MODES))
    raise ValueError(f"Unbekannter Spotlight-Modus '{spec}'. Verfügbar: AUTO, {valid}")


def print_catalog() -> None:
    print("=== VERFÜGBARE VISUAL-MOTIVE (V1 + V2) ===")
    for m in MOTIF_CATALOG:
        sp_lbls = ",".join(SPOTLIGHT_MODES[s][1] for s in m["spots"])
        print(f"  [{m['id']:02d}] {m['name']:<18} ({m['group']} | {m['energy']:<4} | Fokus: {sp_lbls:<13}) -> {m['desc']}")
    print("\n=== SPOTLIGHT-MODI (AUDIO-KOPPLUNG) ===")
    for idx, (name, short, weights) in enumerate(SPOTLIGHT_MODES):
        w_s = ", ".join(f"{w:.0f}" for w in weights)
        print(f"  [{idx}] {name:<16} ({short:<5}) -> weights=[{w_s}] (kick, hihat, click, acid)")


def build_steps(curve: np.ndarray, threshold: float, min_dist: int) -> np.ndarray:
    peaks, _ = signal.find_peaks(curve, height=threshold, distance=min_dist)
    steps = np.zeros(len(curve), dtype=np.float32)
    if len(peaks) > 0:
        impulses = np.zeros(len(curve), dtype=np.float32)
        impulses[peaks] = 1.0
        steps = np.cumsum(impulses, dtype=np.float32)
    return steps


def extract_onset_events(
    curve: np.ndarray,
    fps: int,
    crc: int,
    salt: int,
    threshold: float = 0.28,
    min_dist: int = 4,
    prominence: float = 0.08,
) -> np.ndarray:
    """
    Extrahiert diskrete Sound-Einschläge als (N, 3)-Matrix [time_sec, strength, hit_seed].
    Dadurch entstehen Partikel & Ringe im Shader deterministisch exakt auf echten Hits.
    """
    peaks, _ = signal.find_peaks(curve, height=threshold, distance=min_dist, prominence=prominence)
    if len(peaks) == 0:
        return np.zeros((0, 3), dtype=np.float32)

    times = peaks.astype(np.float32) / float(fps)
    strengths = np.clip(curve[peaks].astype(np.float32), 0.0, 1.0)
    idx_u64 = np.arange(len(peaks), dtype=np.uint64) + 1
    hashes = ((idx_u64 * np.uint64(2654435761)) + np.uint64(crc + salt)) & np.uint64(0xFFFF)
    seeds = (hashes.astype(np.float32)) / 65535.0
    return np.column_stack([times, strengths, seeds]).astype(np.float32)


def run_hailo_embeddings(data: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Berechnet 1000-D Struktur-Embeddings aller 2s-Trackfenster auf dem Hailo-10H."""
    n_frames = int(data["n_frames"])
    spec = data["spec_128"].astype(np.float32)
    kick = data["kick_gate"].astype(np.float32)
    glitch = data["micro_glitch"].astype(np.float32)
    sub = data["sub_pressure"].astype(np.float32)
    acid = data["acid_mid"].astype(np.float32)
    tension = data["lookahead_tension"].astype(np.float32)

    pad = WIN_LEN
    spec_p = np.pad(spec, ((0, pad), (0, 0)), mode="edge")
    kick_p = np.pad(kick, (0, pad), mode="edge")
    glitch_p = np.pad(glitch, (0, pad), mode="edge")
    sub_p = np.pad(sub, (0, pad), mode="edge")
    acid_p = np.pad(acid, (0, pad), mode="edge")
    tension_p = np.pad(tension, (0, pad), mode="edge")

    starts = np.arange(0, n_frames, WIN_HOP, dtype=np.int32)
    n_win = len(starts)

    t_idx = np.linspace(0, WIN_LEN - 1, 224).astype(np.int32)
    f_idx = np.linspace(0, 127, 224).astype(np.int32)

    probs = np.zeros((n_win, 1000), dtype=np.float32)
    t0 = time.perf_counter()

    with hp.VDevice() as vdevice:
        infer_model = vdevice.create_infer_model(str(HEF_PATH))
        infer_model.set_batch_size(1)
        infer_model.output().set_format_type(hp.FormatType.FLOAT32)

        with infer_model.configure() as configured:
            in_shape = tuple(infer_model.input().shape)
            out_shape = tuple(infer_model.output().shape)
            in_buf = np.zeros(in_shape, dtype=np.uint8)
            out_buf = np.zeros(out_shape, dtype=np.float32)

            bindings = configured.create_bindings()
            bindings.input().set_buffer(in_buf)
            bindings.output().set_buffer(out_buf)

            for i, s in enumerate(starts):
                e = s + WIN_LEN
                w_spec = spec_p[s:e]
                ch_r = w_spec[t_idx][:, f_idx]

                rhythm_t = np.clip(0.75 * kick_p[s:e][t_idx] + 0.75 * glitch_p[s:e][t_idx], 0.0, 1.0)
                bass_t = 0.25 + 0.75 * sub_p[s:e][t_idx]
                ch_g = np.sqrt(np.outer(rhythm_t, bass_t))

                freq_profile = np.mean(w_spec, axis=0)[f_idx]
                ch_b = np.clip(
                    0.7 * np.outer(acid_p[s:e][t_idx], freq_profile) + 0.3 * tension_p[s:e][t_idx][:, None],
                    0.0,
                    1.0,
                )

                tile = np.stack([ch_r, ch_g, ch_b], axis=-1)
                np.copyto(in_buf, np.clip(tile * 255.0, 0, 255).astype(np.uint8))
                configured.run([bindings], 5000)
                probs[i] = out_buf.ravel()[:1000]
                if i % 60 == 0 or i == n_win - 1:
                    update_telemetry(
                        stage="HAILO_NPU",
                        track=str(data.get("track_name", "")),
                        pct=100.0 * (i + 1) / max(1, n_win),
                        detail=f"Hailo-10H resnet_v1_50 [{i + 1}/{n_win} tiles @ 224x224x3]",
                    )

                if i == 0 and float(np.sum(probs[0])) < 0.1:
                    raise RuntimeError("Hailo-10H lieferte leeren Output-Buffer.")

    dt = time.perf_counter() - t0
    print(f"[HAILO-10H] {n_win} Struktur-Fenster berechnet in {dt:.2f}s ({n_win / max(dt, 1e-3):.0f} FPS)")

    logits = np.log(np.clip(probs, 1e-7, 1.0))
    logits -= np.mean(logits, axis=1, keepdims=True)
    top4_logits = np.sort(logits, axis=1)[:, -4:][:, ::-1].astype(np.float16)
    norms = np.linalg.norm(logits, axis=1, keepdims=True) + 1e-7
    return (logits / norms).astype(np.float32), starts, top4_logits


def build_bar_segments(
    bar_starts: np.ndarray,
    novelty_f: np.ndarray,
    n_frames: int,
    min_bars: int = 8,
    target_bars: int = 16,
    max_bars: int = 20,
) -> list[tuple[int, int, int, int]]:
    """
    Teilt den Track entlang echter Bar-Downbeats in musikalische Blöcke von 8..20 Bars,
    eingerastet auf lokale Maxima der Hailo-10H Struktur-Novelty.
    Liefert Liste aus (start_frame, end_frame, start_bar, end_bar).
    """
    min_b = max(4, int(min_bars))
    tgt_b = max(min_b, int(target_bars))
    max_b = max(tgt_b + 2, int(max_bars))

    n_bars = len(bar_starts)
    if n_bars <= min_b + 2:
        return [(0, n_frames, 0, max(1, n_bars))]

    cut_bars = [0]
    cur = 0
    while cur < n_bars:
        rem = n_bars - cur
        if rem <= max_b:
            cut_bars.append(n_bars)
            break

        lo_b = cur + min_b
        hi_b = min(n_bars - min_b, cur + max_b)
        if hi_b <= lo_b:
            nxt = min(n_bars, cur + tgt_b)
            if n_bars - nxt < min_b:
                nxt = n_bars
            cut_bars.append(nxt)
            cur = nxt
            continue

        best_b = min(hi_b, max(lo_b, cur + tgt_b))
        best_score = -1e9
        for b in range(lo_b, hi_b + 1):
            fb = int(bar_starts[b])
            nov = float(novelty_f[min(n_frames - 1, max(0, fb))])
            span = b - cur
            phrase_bonus = 0.0
            if span == tgt_b:
                phrase_bonus += 0.10
            if span in (8, 12, 16, 20):
                phrase_bonus += 0.08
            elif span % 4 == 0:
                phrase_bonus += 0.04
            dist_pen = 0.012 * abs(span - tgt_b)
            sc = nov + phrase_bonus - dist_pen
            if sc > best_score:
                best_score = sc
                best_b = b

        cut_bars.append(best_b)
        cur = best_b

    if cut_bars[-1] != n_bars:
        cut_bars.append(n_bars)

    segments: list[tuple[int, int, int, int]] = []
    for i in range(len(cut_bars) - 1):
        b0, b1 = cut_bars[i], cut_bars[i + 1]
        f0 = 0 if b0 == 0 else int(bar_starts[min(n_bars - 1, b0)])
        f1 = n_frames if b1 >= n_bars else int(bar_starts[min(n_bars - 1, b1)])
        if f1 > f0:
            segments.append((f0, f1, b0, b1))

    return segments or [(0, n_frames, 0, max(1, n_bars))]


def measure_channel_activity(curve: np.ndarray, fps: int, is_sustained: bool = False) -> float:
    """Prüft, ob eine Spur im Bar-Fenster ein klares rhythmisches/tonales Pattern spielt (Stille-Veto)."""
    if len(curve) < 12:
        return 0.0
    peaks, _ = signal.find_peaks(curve, height=0.26, distance=4, prominence=0.08)
    dur_s = max(0.5, len(curve) / float(fps))
    rate_score = float(np.clip((len(peaks) / dur_s) / 2.0, 0.0, 1.0))
    dyn_score = float(np.clip(np.percentile(curve, 95) - np.percentile(curve, 25), 0.0, 1.0))
    if is_sustained:
        presence = float(np.mean(curve > 0.32))
        return float(np.clip(0.35 * rate_score + 0.40 * dyn_score + 0.35 * presence, 0.0, 1.0))
    return float(np.clip(0.55 * rate_score + 0.45 * dyn_score, 0.0, 1.0))


def is_spotlight_viable(spot_id: int, act: dict[str, float]) -> bool:
    """Stille-Veto: Verhindert, dass ein Spotlight auf eine pausierende Spur gelegt wird."""
    if spot_id == 0:  # ENSEMBLE
        return max(act.values()) >= 0.12
    if spot_id == 1:  # FOCUS_KICK
        return act["kick"] >= 0.22
    if spot_id == 2:  # FOCUS_HIHAT
        return act["hihat"] >= 0.20
    if spot_id == 3:  # FOCUS_CLICK
        return act["click"] >= 0.19
    if spot_id == 4:  # FOCUS_ACID
        return act["acid"] >= 0.19
    if spot_id == 5:  # DUO_KICK_CLICK
        return act["kick"] >= 0.20 and act["click"] >= 0.17
    if spot_id == 6:  # DUO_KICK_HIHAT
        return act["kick"] >= 0.20 and act["hihat"] >= 0.17
    return True


def spotlight_signal_score(spot_id: int, act: dict[str, float]) -> float:
    """Bewertet, wie prägnant die gewählte Spur-Kombination in diesem Abschnitt spielt."""
    k, h, c, a = act["kick"], act["hihat"], act["click"], act["acid"]
    if spot_id == 0:
        active_cnt = sum(1 for v in (k, h, c, a) if v >= 0.24)
        return 0.25 * (k + h + c + a) + (0.14 if active_cnt >= 3 else -0.10)
    if spot_id == 1:
        return k - 0.18 * max(h, c)
    if spot_id == 2:
        return h + 0.08 * (1.0 - k * 0.4)
    if spot_id == 3:
        return c + 0.10 * (1.0 - k * 0.5)
    if spot_id == 4:
        return a + 0.06
    if spot_id == 5:
        return 0.55 * k + 0.55 * c
    if spot_id == 6:
        return 0.55 * k + 0.55 * h
    return 0.0


def choreograph_track(
    npz_path: Path,
    force: bool = False,
    motifs_filter: str | None = None,
    spotlight_override: str | None = None,
    target_bars: int = 16,
) -> Path:
    choreo_path = CACHE / f"{npz_path.stem}.choreo.npz"
    json_path = CACHE / f"{npz_path.stem}.director.json"

    custom_run = bool(motifs_filter or spotlight_override or target_bars != 16)
    if choreo_path.exists() and not force and not custom_run:
        with np.load(choreo_path, allow_pickle=False) as existing:
            if (
                "v2_choreo" in existing
                and "motif_id" in existing
                and "focus_weights" in existing
                and "click_events" in existing
            ):
                print(f"[CACHE] V2-Choreografie vorhanden: {choreo_path.name} (--force zum Neuberechnen)")
                return choreo_path
        print(f"[UPGRADE] Erweitere Choreografie auf V2 (Benannte Motive & Bar-Spotlights): {choreo_path.name}")

    allowed_ids = parse_motif_filter(motifs_filter)
    fixed_spot = resolve_spotlight_override(spotlight_override)

    data = dict(np.load(npz_path, allow_pickle=False))
    n_frames = int(data["n_frames"])
    fps = int(data["fps"])
    rms = data["rms"].astype(np.float32)
    sub = data["sub_pressure"].astype(np.float32)
    acid = data["acid_mid"].astype(np.float32)
    kick = data["kick_gate"].astype(np.float32)
    glitch = data["micro_glitch"].astype(np.float32)
    tension = data["lookahead_tension"].astype(np.float32)
    spec_cent = data["spectral_centroid"].astype(np.float32)

    ch_kick = data.get("ch_kick", kick).astype(np.float32)
    ch_hihat = data.get("ch_hihat", glitch).astype(np.float32)
    ch_click = data.get("ch_click", glitch).astype(np.float32)
    ch_acid = data.get("ch_acid", acid).astype(np.float32)
    bpm = float(data.get("bpm", 126.0))
    if "bar_starts" in data and len(data["bar_starts"]) > 1:
        bar_starts = data["bar_starts"].astype(np.int32)
    else:
        bar_starts = np.arange(0, n_frames, fps * 2, dtype=np.int32)

    crc = zlib.crc32(npz_path.stem.encode("utf-8")) & 0xFFFFFFFF
    track_seed = float((crc % 10000) / 100.0)
    glitch_ratio = float(np.mean(glitch) / (np.mean(sub) + 0.15))
    pool = [2, 3, 4] if (glitch_ratio > 0.55 or float(np.mean(spec_cent)) > 0.52) else [0, 1, 4]
    accent_name, accent_tuple = ACCENT_PALETTES[pool[crc % len(pool)]]
    accent_rgb = np.array(accent_tuple, dtype=np.float32)

    print(f"[1/3] Starte Hailo-10H Strukturanalyse: {npz_path.stem} ({bpm:.1f} BPM | Akzent: {accent_name})")
    emit_log(f"hailo10h: load resnet_v1_50_h10.hef -> {npz_path.stem[:28]}")
    emb, starts, top4_logits = run_hailo_embeddings(data)
    n_win = len(starts)
    emit_log(f"hailo10h: {n_win} tiles -> svd(k=6) + bar-spotlight solver")

    print(f"[2/3] Berechne Bar-Segmente (~{target_bars} Bars), Stille-Veto & Motiv-Dramaturgie...")
    k_half = min(8, max(2, n_win // 8))
    novelty_w = np.zeros(n_win, dtype=np.float32)
    for w in range(k_half, n_win - k_half):
        past_v = np.mean(emb[w - k_half : w], axis=0)
        fut_v = np.mean(emb[w : w + k_half], axis=0)
        past_v /= np.linalg.norm(past_v) + 1e-7
        fut_v /= np.linalg.norm(fut_v) + 1e-7
        novelty_w[w] = 1.0 - float(np.dot(past_v, fut_v))

    novelty_w = ndimage.gaussian_filter1d(novelty_w, sigma=1.5)
    if np.max(novelty_w) > 1e-6:
        novelty_w /= np.max(novelty_w)

    frame_axis = np.arange(n_frames, dtype=np.float32)
    novelty_f = np.interp(frame_axis, starts.astype(np.float32), novelty_w).astype(np.float32)

    emb_centered = emb - np.mean(emb, axis=0, keepdims=True)
    u_svd, s_svd, _ = np.linalg.svd(emb_centered, full_matrices=False)
    n_comp = min(6, u_svd.shape[1])
    proj = np.zeros((n_win, 6), dtype=np.float32)
    proj[:, :n_comp] = u_svd[:, :n_comp] * s_svd[:n_comp]

    pc1_f = np.interp(frame_axis, starts.astype(np.float32), proj[:, 0]).astype(np.float32)
    pc1_min, pc1_ptp = float(np.min(pc1_f)), float(np.ptp(pc1_f))
    asymmetry = ((pc1_f - pc1_min) / (pc1_ptp + 1e-6)).astype(np.float32)
    asymmetry = ndimage.gaussian_filter1d(asymmetry, sigma=20.0).astype(np.float32)

    min_b = max(4, target_bars // 2)
    max_b = max(min_b + 4, int(round(target_bars * 1.25)))
    segments = build_bar_segments(bar_starts, novelty_f, n_frames, min_b, target_bars, max_b)
    n_segs = len(segments)

    seg_energies = np.array(
        [
            float(0.35 * np.mean(rms[f0:f1]) + 0.25 * np.mean(sub[f0:f1]) + 0.20 * np.mean(ch_hihat[f0:f1]) + 0.20 * np.mean(ch_acid[f0:f1]))
            for (f0, f1, _b0, _b1) in segments
        ],
        dtype=np.float32,
    )
    e_low_q = float(np.percentile(seg_energies, 33)) if n_segs > 2 else 0.28
    e_high_q = float(np.percentile(seg_energies, 68)) if n_segs > 2 else 0.52

    # Deterministische NPU-Signatur pro Motiv zur Kopplung an die 6D-SVD-Klangfarbe
    rng = np.random.default_rng(crc)
    motif_svd_dirs = rng.standard_normal((len(MOTIF_CATALOG), 6)).astype(np.float32)
    motif_svd_dirs /= np.linalg.norm(motif_svd_dirs, axis=1, keepdims=True) + 1e-7

    has_both_groups = (
        any(MOTIF_CATALOG[i]["group"] == "V1" for i in allowed_ids)
        and any(MOTIF_CATALOG[i]["group"] == "V2" for i in allowed_ids)
    )

    motif_id_arr = np.zeros(n_frames, dtype=np.int32)
    spotlight_id_arr = np.zeros(n_frames, dtype=np.int32)
    focus_weights = np.zeros((n_frames, 4), dtype=np.float32)
    scene_id = np.zeros(n_frames, dtype=np.int32)
    variant = np.zeros(n_frames, dtype=np.float32)
    scene_weights = np.zeros((n_frames, 4), dtype=np.float32)

    motif_usage = {m_id: 0 for m_id in allowed_ids}
    prev_motif = -1
    prev_spot = -1
    spots_since_ensemble = 0
    timeline_report: list[dict] = []
    cut_frames: list[int] = []

    for idx, (f0, f1, b0, b1) in enumerate(segments):
        if f0 > 0:
            cut_frames.append(f0)

        act = {
            "kick": measure_channel_activity(ch_kick[f0:f1], fps, is_sustained=False),
            "hihat": measure_channel_activity(ch_hihat[f0:f1], fps, is_sustained=False),
            "click": measure_channel_activity(ch_click[f0:f1], fps, is_sustained=False),
            "acid": measure_channel_activity(ch_acid[f0:f1], fps, is_sustained=True),
        }

        w0 = min(n_win - 1, f0 // WIN_HOP)
        w1 = max(w0 + 1, min(n_win, f1 // WIN_HOP))
        svd_seg = np.mean(proj[w0:w1], axis=0)
        svd_norm = svd_seg / (np.linalg.norm(svd_seg) + 1e-7)

        e_val = float(seg_energies[idx])
        e_tier = "low" if e_val <= e_low_q else ("high" if e_val >= e_high_q else "mid")

        if fixed_spot is not None:
            viable_spots = [fixed_spot] if is_spotlight_viable(fixed_spot, act) else [0]
        else:
            viable_spots = [s for s in range(len(SPOTLIGHT_MODES)) if is_spotlight_viable(s, act)]
            if not viable_spots:
                viable_spots = [0]

        best_pair = (allowed_ids[0], viable_spots[0])
        best_sc = -1e9

        for m_id in allowed_ids:
            m = MOTIF_CATALOG[m_id]
            svd_aff = 0.16 * float(np.dot(motif_svd_dirs[m_id], svd_norm))
            e_bonus = 0.22 if m["energy"] == e_tier else (-0.12 if {m["energy"], e_tier} == {"low", "high"} else 0.05)
            v2_bonus = 0.24 if (has_both_groups and m["group"] == "V2") else 0.0
            rep_pen = -2.2 if (m_id == prev_motif and len(allowed_ids) > 1) else (-0.26 * motif_usage[m_id])

            for s_id in viable_spots:
                compat = 0.38 if s_id in m["spots"] else (-0.25 if m["group"] == "V2" else -0.05)
                sig_sc = 0.50 * spotlight_signal_score(s_id, act)

                # Dramaturgie: Fokus-Wechsel alle 8..20 Bars fördern, ab & zu auf ENSEMBLE öffnen
                spot_dyn = 0.0
                if fixed_spot is None:
                    if s_id == prev_spot and len(viable_spots) > 1:
                        spot_dyn -= 0.34
                    if s_id == 0:
                        if spots_since_ensemble >= 2 and e_tier == "high":
                            spot_dyn += 0.30
                        else:
                            spot_dyn -= 0.18
                    else:
                        spot_dyn += 0.14

                total_sc = compat + sig_sc + e_bonus + v2_bonus + svd_aff + rep_pen + spot_dyn
                if total_sc > best_sc:
                    best_sc = total_sc
                    best_pair = (m_id, s_id)

        chosen_m, chosen_s = best_pair
        m_info = MOTIF_CATALOG[chosen_m]
        sp_name, sp_short, sp_weights = SPOTLIGHT_MODES[chosen_s]
        leg_reg, leg_var = m_info["legacy"]

        motif_usage[chosen_m] += 1
        prev_motif = chosen_m
        prev_spot = chosen_s
        spots_since_ensemble = 0 if chosen_s == 0 else (spots_since_ensemble + 1)

        motif_id_arr[f0:f1] = chosen_m
        spotlight_id_arr[f0:f1] = chosen_s
        focus_weights[f0:f1] = np.array(sp_weights, dtype=np.float32)

        scene_id[f0:f1] = leg_reg
        variant[f0:f1] = float(leg_var)
        scene_weights[f0:f1, leg_reg] = 1.0

        timeline_report.append(
            {
                "segment": idx + 1,
                "start_sec": round(f0 / fps, 2),
                "end_sec": round(f1 / fps, 2),
                "start_bar": int(b0),
                "end_bar": int(b1),
                "bars": int(max(1, b1 - b0)),
                "motif_id": int(chosen_m),
                "motif": m_info["name"],
                "group": m_info["group"],
                "spotlight_id": int(chosen_s),
                "spotlight": sp_name,
                "spotlight_short": sp_short,
                "focus_weights": [float(x) for x in sp_weights],
                "activity": {k: round(v, 3) for k, v in act.items()},
                "regime_id": int(leg_reg),
                "regime": SCENE_NAMES[leg_reg],
                "variant": int(leg_var),
                "energy": round(e_val, 3),
            }
        )

    # Kurze 10-Frame-Rampe (0.16s) auf den Focus-Gewichten an Taktgrenzen gegen hartes Flackern
    focus_weights = ndimage.uniform_filter1d(focus_weights, size=9, axis=0).astype(np.float32)
    focus_weights = np.clip(focus_weights, 0.0, 1.0)

    # Legacy scene_weights Pre-Bleed für Stil (2) IBPV
    for idx in range(n_segs - 1):
        cut_f = segments[idx + 1][0]
        next_reg = int(scene_id[cut_f])
        pre_start = max(0, cut_f - 75)
        bleed = 0.30 * tension[pre_start:cut_f] * glitch[pre_start:cut_f]
        scene_weights[pre_start:cut_f, next_reg] += bleed

    row_sums = np.sum(scene_weights, axis=1, keepdims=True) + 1e-7
    scene_weights = (scene_weights / row_sums).astype(np.float32)

    complexity = np.clip(
        1.8 + 2.4 * rms + 1.4 * glitch + 1.2 * tension + 0.5 * (scene_id / 3.0),
        1.5,
        6.5,
    ).astype(np.float32)
    complexity = ndimage.gaussian_filter1d(complexity, sigma=6.0).astype(np.float32)
    feedback = np.clip(0.50 + 0.24 * sub + 0.14 * tension - 0.18 * kick, 0.35, 0.87).astype(np.float32)

    beat_step = build_steps(ch_kick, threshold=0.38, min_dist=10)
    glitch_step = build_steps(ch_hihat + 0.5 * ch_click, threshold=0.45, min_dist=4)
    phase = (np.cumsum(0.015 + 0.055 * rms + 0.075 * tension, dtype=np.float64)).astype(np.float32)

    # Diskrete Event-Tabellen für echte Onset-Partikel & Sichelringe im V2-Shader
    kick_events = extract_onset_events(ch_kick, fps, crc, salt=101, threshold=0.32, min_dist=9, prominence=0.10)
    hihat_events = extract_onset_events(ch_hihat, fps, crc, salt=202, threshold=0.30, min_dist=4, prominence=0.09)
    click_events = extract_onset_events(ch_click, fps, crc, salt=303, threshold=0.27, min_dist=4, prominence=0.08)
    acid_events = extract_onset_events(ch_acid, fps, crc, salt=404, threshold=0.34, min_dist=10, prominence=0.09)

    transient_sum = ch_kick + 0.85 * ch_hihat
    invert_strobe = np.zeros(n_frames, dtype=np.float32)
    last_flash = -999
    cut_set = set(cut_frames)
    for f in range(n_frames):
        # In den ruhigen 3D-Tiefenmotiven (12..17) Strobe-Invert unterdrücken, damit Schwarz echt bleibt
        if motif_id_arr[f] >= 12:
            continue
        is_cut_hit = (f in cut_set) and (transient_sum[f] > 0.55)
        is_peak_hit = (ch_kick[f] > 0.90) and (tension[f] > 0.65)
        if (is_cut_hit or is_peak_hit) and (f - last_flash > int(3.5 * fps)):
            invert_strobe[f : min(n_frames, f + 2)] = 1.0
            last_flash = f

    print(
        f"[3/3] Speichere V2-Choreografie ({n_segs} Bar-Blöcke | "
        f"Events K:{len(kick_events)} H:{len(hihat_events)} C:{len(click_events)} A:{len(acid_events)}) -> {choreo_path.name}"
    )
    np.savez_compressed(
        choreo_path,
        v2_choreo=np.int32(V2_CHOREO_VERSION),
        motif_id=motif_id_arr,
        spotlight_id=spotlight_id_arr,
        focus_weights=focus_weights,
        kick_events=kick_events,
        hihat_events=hihat_events,
        click_events=click_events,
        acid_events=acid_events,
        bpm=np.float32(bpm),
        scene_id=scene_id,
        variant=variant,
        track_seed=np.float32(track_seed),
        accent_rgb=accent_rgb,
        scene_weights=scene_weights,
        complexity=complexity,
        asymmetry=asymmetry,
        feedback=feedback,
        beat_step=beat_step,
        glitch_step=glitch_step,
        phase=phase,
        invert_strobe=invert_strobe,
        win_hop=np.int32(WIN_HOP),
        top4_logits=top4_logits,
        svd_6d=proj.astype(np.float16),
        novelty_w=novelty_w.astype(np.float16),
    )
    emit_log(f"solver_v2: {n_segs} blocks | {bpm:.1f}bpm | dna={accent_name}")

    report = {
        "v2_choreo": V2_CHOREO_VERSION,
        "track": npz_path.stem,
        "duration_sec": round(n_frames / fps, 2),
        "bpm": round(bpm, 2),
        "total_bars": int(len(bar_starts)),
        "target_bars": int(target_bars),
        "track_seed": track_seed,
        "accent": accent_name,
        "total_scenes": n_segs,
        "event_counts": {
            "kick": int(len(kick_events)),
            "hihat": int(len(hihat_events)),
            "click": int(len(click_events)),
            "acid": int(len(acid_events)),
        },
        "timeline": timeline_report,
    }
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return choreo_path


def main() -> None:
    parser = argparse.ArgumentParser(description="V2 Hailo-10H KI-Choreograf (Motiv-Registry & Bar-Spotlight)")
    parser.add_argument("query", nargs="?", default=None, help="Teilname des gecachten Tracks oder 'all'")
    parser.add_argument("--force", action="store_true", help="Choreografie neu berechnen")
    parser.add_argument("--list-motifs", action="store_true", help="Alle 18 benannten Motive & Spotlights anzeigen")
    parser.add_argument("--motifs", default=None, help="Filter: 'all', 'v1', 'v2' oder Kommaliste (z.B. 'GYRO_SPIKE,FROST_DROPS')")
    parser.add_argument("--spotlight", default=None, help="Fester Fokus: AUTO, ENSEMBLE, FOCUS_KICK, FOCUS_HIHAT, FOCUS_CLICK, FOCUS_ACID, DUO_KICK_CLICK, DUO_KICK_HIHAT")
    parser.add_argument("--bars", type=int, default=16, help="Ziel-Blocklänge in Bars für Fokus-/Motivwechsel (Standard: 16)")
    args = parser.parse_args()

    if args.list_motifs:
        print_catalog()
        return

    npz_files = sorted(p for p in CACHE.glob("*.npz") if not p.name.endswith(".choreo.npz"))
    if not npz_files:
        print(f"Keine Track-Blueprints in {CACHE} gefunden. Erst src/deconstructor.py starten.")
        sys.exit(1)

    if args.query and args.query.lower() != "all":
        q = args.query.lower()
        npz_files = [p for p in npz_files if q in p.name.lower()]

    if not npz_files:
        print(f"Kein Blueprint passend zu '{args.query}' gefunden.")
        sys.exit(1)

    for f in npz_files:
        choreograph_track(
            f,
            force=args.force,
            motifs_filter=args.motifs,
            spotlight_override=args.spotlight,
            target_bars=args.bars,
        )


if __name__ == "__main__":
    main()