#!/usr/bin/env python3
"""
Modul 2: Hailo-10H KI-Choreograf.
Jagt 2D-Spektral-/Rhythmus-Tensoren durch resnet_v1_50_h10.hef auf der NPU,
erkennt Strukturbrüche und baut Regie-Kurven inkl. Track-DNA & Sub-Varianten.
"""
import argparse
import json
import sys
import time
import zlib
from pathlib import Path

import hailo_platform as hp
import numpy as np
from scipy import cluster, ndimage, signal
from telemetry import emit_log, update_telemetry

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "cache"
HEF_PATH = Path("/usr/share/hailo-models/resnet_v1_50_h10.hef")

SCENE_NAMES = [
    "VOID_SCANNER",          # 0: Seismik / Vertikal-Telemetrie / Sonar-Kreuz
    "RADIAL_MECHANICS",      # 1: Sektor-Ringe / Polygon-Iris / Encoder-Scheibe
    "ORTHO_MATRIX",          # 2: Quadtree-Barcodes / Ikeda-Bitmatrix / Bauhaus-Scherung
    "INTERFERENCE_LATTICE",  # 3: KIFS-Faltung / Schaltkreis-Labyrinth / Dual-Moiré
]

ACCENT_PALETTES = [
    ("SIGNAL_RED", (1.00, 0.18, 0.07)),
    ("SODIUM_AMBER", (1.00, 0.65, 0.05)),
    ("ICE_CYAN", (0.05, 0.88, 1.00)),
    ("ACID_PHOSPHOR", (0.72, 1.00, 0.10)),
    ("PURE_MONO", (1.00, 1.00, 1.00)),
]

WIN_LEN = 120  # 2.0s Kontextfenster @ 60 FPS
WIN_HOP = 30   # 0.5s Schrittweite


def build_steps(curve: np.ndarray, threshold: float, min_dist: int) -> np.ndarray:
    """Erzeugt diskrete Sprung-Stufen auf echten Transienten statt weichem Sinus-Wabern."""
    peaks, _ = signal.find_peaks(curve, height=threshold, distance=min_dist)
    steps = np.zeros(len(curve), dtype=np.float32)
    if len(peaks) > 0:
        impulses = np.zeros(len(curve), dtype=np.float32)
        impulses[peaks] = 1.0
        steps = np.cumsum(impulses, dtype=np.float32)
    return steps


def run_hailo_embeddings(data: dict) -> tuple[np.ndarray, np.ndarray]:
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


def choreograph_track(npz_path: Path, force: bool = False) -> Path:
    choreo_path = CACHE / f"{npz_path.stem}.choreo.npz"
    json_path = CACHE / f"{npz_path.stem}.director.json"
    
    if choreo_path.exists() and not force:
        with np.load(choreo_path, allow_pickle=False) as existing:
            if "variant" in existing and "track_seed" in existing and "accent_rgb" in existing and "svd_6d" in existing:
                print(f"[CACHE] Choreografie vorhanden: {choreo_path.name} (--force zum Neuberechnen)")
                return choreo_path
        print(f"[UPGRADE] Erweitere Choreografie um Track-DNA & Sub-Varianten: {choreo_path.name}")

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

    # Deterministische Track-DNA aus Dateiname + akustischem Schwerpunkt
    crc = zlib.crc32(npz_path.stem.encode("utf-8")) & 0xFFFFFFFF
    track_seed = float((crc % 10000) / 100.0)
    glitch_ratio = float(np.mean(glitch) / (np.mean(sub) + 0.15))
    if glitch_ratio > 0.55 or float(np.mean(spec_cent)) > 0.52:
        pool = [2, 3, 4]  # Eher IDM / hochfrequente Glitch-Ästhetik
    else:
        pool = [0, 1, 4]  # Eher dunkler Sub-Minimal / Plastikman
    accent_name, accent_tuple = ACCENT_PALETTES[pool[crc % len(pool)]]
    accent_rgb = np.array(accent_tuple, dtype=np.float32)

    print(f"[1/3] Starte Hailo-10H Strukturanalyse für: {npz_path.stem} (Akzent: {accent_name})")
    emit_log(f"hailo10h: load resnet_v1_50_h10.hef -> {npz_path.stem[:30]}")
    emb, starts, top4_logits = run_hailo_embeddings(data)
    n_win = len(starts)
    emit_log(f"hailo10h: {n_win} tensors inferred -> svd(k=6) + kmeans2(k=4)")

    print("[2/3] Berechne Szenenwechsel, 12 Sub-Varianten & Transienten-Quantisierung...")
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

    min_win_dist = max(4, int(6.5 * fps / WIN_HOP))
    cut_wins, _ = signal.find_peaks(novelty_w, height=0.25, distance=min_win_dist, prominence=0.07)
    raw_cuts = [0] + [int(starts[w]) for w in cut_wins] + [n_frames]

    transient_sum = kick + 0.85 * glitch
    snapped_cuts = [0]
    for c in raw_cuts[1:-1]:
        lo = max(1, c - 24)
        hi = min(n_frames - 1, c + 24)
        best = lo + int(np.argmax(transient_sum[lo:hi]))
        if best - snapped_cuts[-1] >= fps * 4:
            snapped_cuts.append(best)
    snapped_cuts.append(n_frames)

    emb_centered = emb - np.mean(emb, axis=0, keepdims=True)
    u_svd, s_svd, _ = np.linalg.svd(emb_centered, full_matrices=False)
    n_comp = min(6, u_svd.shape[1])
    proj = u_svd[:, :n_comp] * s_svd[:n_comp]

    frame_axis = np.arange(n_frames, dtype=np.float32)
    pc1_f = np.interp(frame_axis, starts.astype(np.float32), proj[:, 0]).astype(np.float32)
    pc1_min, pc1_ptp = float(np.min(pc1_f)), float(np.ptp(pc1_f))
    asymmetry = ((pc1_f - pc1_min) / (pc1_ptp + 1e-6)).astype(np.float32)
    asymmetry = ndimage.gaussian_filter1d(asymmetry, sigma=20.0).astype(np.float32)

    n_segs = len(snapped_cuts) - 1
    seg_feats = np.zeros((n_segs, n_comp + 2), dtype=np.float32)
    seg_energy = np.zeros(n_segs, dtype=np.float32)

    for idx in range(n_segs):
        f0, f1 = snapped_cuts[idx], snapped_cuts[idx + 1]
        w0 = min(n_win - 1, f0 // WIN_HOP)
        w1 = max(w0 + 1, min(n_win, f1 // WIN_HOP))
        seg_feats[idx, :n_comp] = np.mean(proj[w0:w1], axis=0)
        e_val = float(
            0.35 * np.mean(rms[f0:f1])
            + 0.25 * np.mean(sub[f0:f1])
            + 0.25 * np.mean(glitch[f0:f1])
            + 0.15 * np.mean(acid[f0:f1])
        )
        seg_feats[idx, n_comp] = e_val * 2.0
        seg_feats[idx, n_comp + 1] = float(np.mean(glitch[f0:f1])) * 1.5
        seg_energy[idx] = e_val

    k_clusters = min(4, n_segs)
    if k_clusters > 1:
        init_idx = np.linspace(0, n_segs - 1, k_clusters).astype(int)
        order_e = np.argsort(seg_energy)
        init_mat = seg_feats[order_e[init_idx]]
        _, labels = cluster.vq.kmeans2(seg_feats, init_mat, iter=25, minit="matrix")
        cluster_e = [
            float(np.mean(seg_energy[labels == cid])) if np.any(labels == cid) else -1.0
            for cid in range(k_clusters)
        ]
        rank_map = {old: new for new, old in enumerate(np.argsort(cluster_e))}
        seg_regimes = [int(rank_map[int(lbl)] * (3 // max(1, k_clusters - 1))) for lbl in labels]
    else:
        seg_regimes = [2]

    for idx in range(1, n_segs):
        if seg_regimes[idx] == seg_regimes[idx - 1]:
            if seg_energy[idx] > np.median(seg_energy):
                seg_regimes[idx] = 3 if seg_regimes[idx] == 2 else 2
            else:
                seg_regimes[idx] = 1 if seg_regimes[idx] == 0 else 0

    scene_id = np.zeros(n_frames, dtype=np.int32)
    variant = np.zeros(n_frames, dtype=np.float32)
    scene_weights = np.zeros((n_frames, 4), dtype=np.float32)
    regime_counter = [int((crc >> (r * 4)) & 0x3) for r in range(4)]
    timeline_report = []

    for idx in range(n_segs):
        f0, f1 = snapped_cuts[idx], snapped_cuts[idx + 1]
        reg = seg_regimes[idx]
        var_id = regime_counter[reg] % 3
        regime_counter[reg] += 1

        scene_id[f0:f1] = reg
        variant[f0:f1] = float(var_id)
        scene_weights[f0:f1, reg] = 1.0
        timeline_report.append(
            {
                "segment": idx + 1,
                "start_sec": round(f0 / fps, 2),
                "end_sec": round(f1 / fps, 2),
                "regime_id": reg,
                "regime": SCENE_NAMES[reg],
                "variant": var_id,
                "energy": round(float(seg_energy[idx]), 3),
            }
        )

    for idx in range(n_segs - 1):
        cut_f = snapped_cuts[idx + 1]
        next_reg = seg_regimes[idx + 1]
        pre_start = max(0, cut_f - 90)
        bleed = 0.32 * tension[pre_start:cut_f] * glitch[pre_start:cut_f]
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

    beat_step = build_steps(kick, threshold=0.40, min_dist=10)
    glitch_step = build_steps(glitch, threshold=0.45, min_dist=4)
    phase = (np.cumsum(0.015 + 0.055 * rms + 0.075 * tension, dtype=np.float64)).astype(np.float32)

    invert_strobe = np.zeros(n_frames, dtype=np.float32)
    last_flash = -999
    cut_set = set(snapped_cuts[1:-1])
    for f in range(n_frames):
        is_cut_hit = (f in cut_set) and (transient_sum[f] > 0.55)
        is_peak_hit = (kick[f] > 0.90) and (tension[f] > 0.65)
        if (is_cut_hit or is_peak_hit) and (f - last_flash > int(3.5 * fps)):
            invert_strobe[f : min(n_frames, f + 2)] = 1.0
            last_flash = f

    print(f"[3/3] Speichere Choreografie ({n_segs} Szenen) -> {choreo_path.name}")
    np.savez_compressed(
        choreo_path,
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
    emit_log(f"solver: {n_segs} regimes quantized | dna={accent_name}")

    report = {
        "track": npz_path.stem,
        "duration_sec": round(n_frames / fps, 2),
        "track_seed": track_seed,
        "accent": accent_name,
        "total_scenes": n_segs,
        "total_beat_steps": int(beat_step[-1]) if n_frames else 0,
        "total_glitch_steps": int(glitch_step[-1]) if n_frames else 0,
        "total_strobe_flashes": int(np.sum(invert_strobe > 0.5) // 2),
        "timeline": timeline_report,
    }
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return choreo_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Hailo-10H KI-Choreograf")
    parser.add_argument("query", nargs="?", default=None, help="Teilname des gecachten Tracks oder 'all'")
    parser.add_argument("--force", action="store_true", help="Choreografie neu berechnen")
    args = parser.parse_args()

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
        choreograph_track(f, force=args.force)
        if "variant" in existing and "track_seed" in existing and "accent_rgb" in existing and "svd_6d" in existing:


if __name__ == "__main__":
    main()