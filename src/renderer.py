#!/usr/bin/env python3
"""
Modul 3 (V2): Headless EGL/ModernGL Renderer -> FFmpeg HEVC (60 FPS).
Unterstützt Stil (1) CONSTRUCT V2 (18 benannte Motive, Bar-Spotlights & Onset-Partikel)
sowie Stil (2) IBPV (ibpv.glsl), inkl. /dev/shm Live-Telemetrie & Direkt-Motivwahl.
"""
import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault("MESA_GL_VERSION_OVERRIDE", "3.3")
os.environ.setdefault("MESA_GLSL_VERSION_OVERRIDE", "330")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import moderngl
import numpy as np

from choreographer import (
    MOTIF_CATALOG,
    MOTIF_NAMES,
    SCENE_NAMES,
    SPOTLIGHT_MODES,
    choreograph_track,
    print_catalog,
    resolve_motif_name,
    resolve_spotlight_override,
)
from deconstructor import analyze_track
from ibpv import bind_ibpv_uniforms, load_shader_source
from library import (
    RENDERS,
    STYLE_IBPV,
    iter_audio_entries,
    move_from_inbox,
    normalize_style,
    render_filename,
    resolve_audio_input,
)
from telemetry import emit_log, update_telemetry

VERTEX_SHADER = """
#version 330
in vec2 in_vert;
out vec2 v_uv;
void main() {
    v_uv = in_vert * 0.5 + 0.5;
    gl_Position = vec4(in_vert, 0.0, 1.0);
}
"""

RESOLUTIONS = {
    "720p": (1280, 720),
    "1080p": (1920, 1080),
    "4k": (3840, 2160),
}
SPARK_CHARS = "._-=+*#%@"

MAX_KICK_EV = 8
MAX_HIHAT_EV = 12
MAX_CLICK_EV = 32
MAX_ACID_EV = 8


def set_u(prog: moderngl.Program, name: str, value) -> None:
    if name in prog:
        prog[name].value = value


def set_u_vec4_array(prog: moderngl.Program, name: str, arr_f4: np.ndarray) -> None:
    if name in prog:
        u = prog[name]
        n = u.array_length
        buf = np.ascontiguousarray(arr_f4[:n], dtype=np.float32).tobytes()
        u.write(buf)


def compute_bar_phase(bar_starts: np.ndarray, total_frames: int, bpm: float, fps: int) -> np.ndarray:
    """Erzeugt eine kontinuierliche Takt-Phase [0.0 .. 1.0) pro 4/4-Bar."""
    frames_per_bar = max(16.0, (60.0 / max(60.0, bpm)) * 4.0 * fps)
    if bar_starts is None or len(bar_starts) < 2:
        return (np.mod(np.arange(total_frames, dtype=np.float32), frames_per_bar) / frames_per_bar).astype(np.float32)

    bs = bar_starts.astype(np.float64)
    bar_nums = np.arange(len(bs), dtype=np.float64)

    # Extrapolation vor dem ersten und nach dem letzten Downbeat
    lead_bars = bs[0] / frames_per_bar
    tail_bars = (total_frames - bs[-1]) / frames_per_bar
    xp = np.concatenate(([0.0], bs, [float(total_frames)])) if bs[0] > 0 else np.concatenate((bs, [float(total_frames)]))
    fp = (
        np.concatenate(([-lead_bars], bar_nums, [bar_nums[-1] + tail_bars]))
        if bs[0] > 0
        else np.concatenate((bar_nums, [bar_nums[-1] + tail_bars]))
    )

    cont_bar = np.interp(np.arange(total_frames, dtype=np.float64), xp, fp)
    return np.mod(cont_bar, 1.0).astype(np.float32)


def prepare_weighted_events(
    events: np.ndarray | None,
    focus_col: np.ndarray,
    fps: int,
    total_frames: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Gewichtet die Stärke jedes Sound-Hits mit dem zum Trefferzeitpunkt aktiven Spotlight-Fokus."""
    if events is None or len(events) == 0:
        return np.zeros((0, 3), dtype=np.float32), np.zeros(0, dtype=np.float32)
    ev = events.astype(np.float32)
    hit_frames = np.clip(np.round(ev[:, 0] * fps).astype(np.int32), 0, max(0, total_frames - 1))
    eff_strength = ev[:, 1] * focus_col[hit_frames]
    return ev, eff_strength.astype(np.float32)


def pack_recent_events(
    events: np.ndarray,
    eff_strength: np.ndarray,
    t_sec: float,
    max_slots: int,
    max_age: float,
) -> np.ndarray:
    """
    Packt die jüngsten aktiven Sound-Einschläge als (max_slots, 4) float32-Array:
    vec4(age_sec, eff_strength, hit_seed, hit_index). Leere Slots haben age_sec = -1.0.
    """
    out = np.zeros((max_slots, 4), dtype=np.float32)
    out[:, 0] = -1.0
    if len(events) == 0:
        return out

    times = events[:, 0]
    hi = int(np.searchsorted(times, t_sec, side="right"))
    slot = 0
    for idx in range(hi - 1, -1, -1):
        age = t_sec - float(times[idx])
        if age > max_age:
            break
        st = float(eff_strength[idx])
        if st <= 0.035:
            continue
        out[slot, 0] = age
        out[slot, 1] = st
        out[slot, 2] = float(events[idx, 2])
        out[slot, 3] = float(idx % 2048)
        slot += 1
        if slot >= max_slots:
            break
    return out


def make_slice_tag(
    start_sec: float,
    duration_sec: float,
    is_partial: bool,
    motif_override: str | None = None,
    spotlight_override: str | None = None,
) -> str:
    tag = f"_{int(start_sec)}s-{int(start_sec + duration_sec)}s" if is_partial else "_FULL"
    if motif_override:
        m_name = resolve_motif_name(motif_override)["name"]
        tag += f"_{m_name}"
    if spotlight_override and spotlight_override.strip().upper() != "AUTO":
        sp_idx = resolve_spotlight_override(spotlight_override)
        if sp_idx is not None:
            tag += f"_{SPOTLIGHT_MODES[sp_idx][1].replace('+', '')}"
    return tag


def build_output_path(
    audio_path: Path,
    res_key: str,
    style_id: str,
    start_sec: float,
    duration_sec: float,
    motif_override: str | None = None,
    spotlight_override: str | None = None,
) -> Path:
    is_slice = start_sec > 0.0 or duration_sec > 0.0
    slice_tag = make_slice_tag(start_sec, duration_sec, is_slice, motif_override, spotlight_override)
    return RENDERS / render_filename(audio_path.stem, res_key, style_id, slice_tag)


def render_track(
    track_input: Path | str,
    res_key: str = "1080p",
    start_sec: float = 0.0,
    duration_sec: float = 0.0,
    crf: int = 23,
    preset: str = "ultrafast",
    style: str = "1",
    overwrite: bool = False,
    motif_override: str | None = None,
    motifs_filter: str | None = None,
    spotlight_override: str | None = None,
    target_bars: int = 16,
    force_dsp: bool = False,
    force_choreo: bool = False,
) -> Path:
    audio_path, _album = resolve_audio_input(str(track_input))
    style_id = normalize_style(style)
    RENDERS.mkdir(parents=True, exist_ok=True)

    is_standard_full = (
        start_sec == 0.0
        and duration_sec == 0.0
        and not motif_override
        and not motifs_filter
        and not spotlight_override
    )
    expected_out = build_output_path(
        audio_path, res_key, style_id, start_sec, duration_sec, motif_override, spotlight_override
    )
    if expected_out.exists() and not overwrite and is_standard_full:
        print(f"[SKIP] Master existiert bereits: {expected_out.name} (--overwrite zum Neu-Rendern)")
        return expected_out

    npz_path = analyze_track(audio_path, force=force_dsp)
    # Bei reinem Einzel-Motiv-Test (--motif) bestehenden Full-Choreo-Cache nicht überschreiben
    choreo_spot = spotlight_override if not motif_override else None
    choreo_path = choreograph_track(
        npz_path,
        force=force_choreo,
        motifs_filter=motifs_filter,
        spotlight_override=choreo_spot,
        target_bars=target_bars,
    )

    audio_data = dict(np.load(npz_path, allow_pickle=False))
    choreo_data = dict(np.load(choreo_path, allow_pickle=False))

    fps = int(audio_data["fps"])
    total_frames = int(audio_data["n_frames"])
    width, height = RESOLUTIONS[res_key]

    start_frame = max(0, min(total_frames - 1, int(round(start_sec * fps))))
    if duration_sec > 0.0:
        end_frame = min(total_frames, start_frame + int(round(duration_sec * fps)))
    else:
        end_frame = total_frames

    n_render = end_frame - start_frame
    actual_start = start_frame / fps
    actual_dur = n_render / fps
    is_partial = (start_frame > 0) or (end_frame < total_frames)

    slice_tag = make_slice_tag(actual_start, actual_dur, is_partial, motif_override, spotlight_override)
    out_name = render_filename(audio_path.stem, res_key, style_id, slice_tag)
    out_path = RENDERS / out_name
    tmp_path = RENDERS / out_name.replace(".mp4", ".part.mp4")

    frag_src = load_shader_source(style_id)
    style_tag = "IBPV" if style_id == STYLE_IBPV else "CONSTRUCT_V2"

    # Basis-Kanäle & V2-Einzelspuren laden
    sub = audio_data["sub_pressure"].astype(np.float32)
    low = audio_data["low_pulse"].astype(np.float32)
    mid = audio_data["acid_mid"].astype(np.float32)
    high = audio_data["high_air"].astype(np.float32)
    kick = audio_data["kick_gate"].astype(np.float32)
    glitch = audio_data["micro_glitch"].astype(np.float32)
    tension = audio_data["lookahead_tension"].astype(np.float32)
    centroid = audio_data["spectral_centroid"].astype(np.float32)
    rms = audio_data["rms"].astype(np.float32)
    spec_raw = audio_data["spec_128"]

    ch_kick = audio_data.get("ch_kick", kick).astype(np.float32)
    ch_hihat = audio_data.get("ch_hihat", glitch).astype(np.float32)
    ch_click = audio_data.get("ch_click", glitch).astype(np.float32)
    ch_acid = audio_data.get("ch_acid", mid).astype(np.float32)
    bpm = float(audio_data.get("bpm", choreo_data.get("bpm", 126.0)))
    bar_index = audio_data.get("bar_index", np.arange(total_frames, dtype=np.int32) // (fps * 2))
    bar_starts = audio_data.get("bar_starts", np.arange(0, total_frames, fps * 2, dtype=np.int32))
    bar_phase = compute_bar_phase(bar_starts, total_frames, bpm, fps)

    scene_w = choreo_data["scene_weights"].astype(np.float32).copy()
    scene_id = choreo_data["scene_id"].astype(np.int32).copy()
    variant = choreo_data["variant"].astype(np.float32).copy()
    complexity = choreo_data["complexity"].astype(np.float32)
    asymmetry = choreo_data["asymmetry"].astype(np.float32)
    feedback = choreo_data["feedback"].astype(np.float32)
    beat_step = choreo_data["beat_step"].astype(np.float32)
    glitch_step = choreo_data["glitch_step"].astype(np.float32)
    phase = choreo_data["phase"].astype(np.float32)
    invert = choreo_data["invert_strobe"].astype(np.float32).copy()

    motif_id = choreo_data.get("motif_id", scene_id * 3 + variant.astype(np.int32)).astype(np.int32).copy()
    spotlight_id = choreo_data.get("spotlight_id", np.zeros(total_frames, dtype=np.int32)).astype(np.int32).copy()
    focus_w = choreo_data.get("focus_weights", np.ones((total_frames, 4), dtype=np.float32)).astype(np.float32).copy()

    # In-Memory Override für gezielte Motiv-/Spotlight-Tests ohne NPU-Neulauf
    if motif_override:
        m_info = resolve_motif_name(motif_override)
        m_idx = int(m_info["id"])
        leg_reg, leg_var = m_info["legacy"]
        motif_id[:] = m_idx
        scene_id[:] = leg_reg
        variant[:] = float(leg_var)
        scene_w[:] = 0.0
        scene_w[:, leg_reg] = 1.0
        if m_idx >= 12:
            invert[:] = 0.0
        if not spotlight_override:
            def_spot = int(m_info["spots"][0])
            spotlight_id[:] = def_spot
            focus_w[:] = np.array(SPOTLIGHT_MODES[def_spot][2], dtype=np.float32)

    if spotlight_override:
        sp_idx = resolve_spotlight_override(spotlight_override)
        if sp_idx is not None:
            spotlight_id[:] = sp_idx
            focus_w[:] = np.array(SPOTLIGHT_MODES[sp_idx][2], dtype=np.float32)

    # In FROST_DROPS (17) im Duo-Modus (5: K+CLK) auch die 4-spaltigen Acid-Punktmatrizen zulassen
    eff_focus = focus_w.copy()
    frost_duo_mask = (motif_id == 17) & (spotlight_id == 5)
    if np.any(frost_duo_mask):
        eff_focus[frost_duo_mask, 3] = np.maximum(eff_focus[frost_duo_mask, 3], eff_focus[frost_duo_mask, 2])

    kick_ev, kick_eff = prepare_weighted_events(choreo_data.get("kick_events"), eff_focus[:, 0], fps, total_frames)
    hihat_ev, hihat_eff = prepare_weighted_events(choreo_data.get("hihat_events"), eff_focus[:, 1], fps, total_frames)
    click_ev, click_eff = prepare_weighted_events(choreo_data.get("click_events"), eff_focus[:, 2], fps, total_frames)
    acid_ev, acid_eff = prepare_weighted_events(choreo_data.get("acid_events"), eff_focus[:, 3], fps, total_frames)

    win_hop = int(choreo_data.get("win_hop", 30))
    top4_logits = choreo_data.get("top4_logits")
    svd_6d = choreo_data.get("svd_6d")
    novelty_w = choreo_data.get("novelty_w")

    print(f"\n=== RENDER START [{style_tag}]: {audio_path.name} ===")
    print(
        f"Auflösung: {width}x{height} @ {fps} FPS | BPM: {bpm:.1f} | "
        f"Abschnitt: {actual_start:.1f}s .. {actual_start + actual_dur:.1f}s ({n_render} Frames)"
    )
    if motif_override or spotlight_override:
        print(f"Override:  motif={motif_override or 'AUTO'} | spotlight={spotlight_override or 'AUTO'}")
    print(f"Ziel:      {out_path.name}")

    ctx = moderngl.create_standalone_context(backend="egl")
    prog = ctx.program(vertex_shader=VERTEX_SHADER, fragment_shader=frag_src)

    quad = np.array([-1.0, -1.0, 1.0, -1.0, -1.0, 1.0, 1.0, 1.0], dtype="f4")
    vbo = ctx.buffer(quad.tobytes())
    vao = ctx.simple_vertex_array(prog, vbo, "in_vert")

    tex_a = ctx.texture((width, height), 4)
    tex_b = ctx.texture((width, height), 4)
    for t in (tex_a, tex_b):
        t.filter = (moderngl.LINEAR, moderngl.LINEAR)
        t.repeat_x = False
        t.repeat_y = False

    fbo_a = ctx.framebuffer(color_attachments=[tex_a])
    fbo_b = ctx.framebuffer(color_attachments=[tex_b])
    for fb in (fbo_a, fbo_b):
        fb.use()
        ctx.clear(0.0, 0.0, 0.0, 1.0)

    spec_u8 = np.clip(spec_raw.astype(np.float32) * 255.0, 0, 255).astype(np.uint8)
    spec_padded = np.pad(spec_u8, ((63, 0), (0, 0)), mode="constant")
    spec_tex = ctx.texture((128, 64), 1, dtype="f1")
    spec_tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
    spec_tex.repeat_x = False
    spec_tex.repeat_y = False

    track_seed = float(choreo_data["track_seed"])
    accent = choreo_data["accent_rgb"]

    set_u(prog, "u_spec_tex", 0)
    set_u(prog, "u_prev_tex", 1)
    set_u(prog, "u_res", (float(width), float(height)))
    set_u(prog, "u_seed", track_seed)
    set_u(prog, "u_accent", (float(accent[0]), float(accent[1]), float(accent[2])))
    set_u(prog, "u_bpm", float(bpm))

    ffmpeg_cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{width}x{height}", "-r", str(fps),
        "-i", "pipe:0",
        "-ss", f"{actual_start:.3f}",
        "-t", f"{actual_dur:.3f}",
        "-i", str(audio_path),
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", "vflip,format=yuv420p",
        "-c:v", "libx265", "-preset", preset, "-crf", str(crf),
        "-x265-params", "pools=3:frame-threads=1:rc-lookahead=10",
        "-tag:v", "hvc1",
        "-c:a", "aac", "-b:a", "320k",
        "-shortest",
        str(tmp_path),
    ]

    proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE)

    emit_log(f"v3d_egl[{style_tag}]: {width}x{height}@{fps} -> libx265(crf={crf}) pipe opened")
    last_telem_t = 0.0
    last_logged_key = ""
    last_stream_log_t = time.perf_counter()
    last_win_logged = -1
    last_b_step = -1
    last_g_step = -1
    prev_rendered_motif = -1

    warmup_start = max(0, start_frame - 30)
    t0 = time.perf_counter()
    ping = True

    try:
        for f in range(warmup_start, end_frame):
            target_fbo = fbo_a if ping else fbo_b
            prev_fbo = fbo_b if ping else fbo_a
            prev_tex = tex_b if ping else tex_a
            ping = not ping

            t_sec = float(f / fps)
            sw = scene_w[f]
            cur_motif = int(np.clip(motif_id[f], 0, len(MOTIF_CATALOG) - 1))
            cur_spot = int(np.clip(spotlight_id[f], 0, len(SPOTLIGHT_MODES) - 1))
            fw = eff_focus[f]

            # Bei hartem Motivwechsel auf dem Downbeat alten Feedback-Buffer leeren
            if style_id != STYLE_IBPV and prev_rendered_motif != -1 and cur_motif != prev_rendered_motif:
                prev_fbo.use()
                ctx.clear(0.0, 0.0, 0.0, 1.0)
            prev_rendered_motif = cur_motif

            target_fbo.use()

            if style_id == STYLE_IBPV:
                bind_ibpv_uniforms(
                    prog,
                    width,
                    height,
                    t_sec,
                    sw,
                    int(variant[f]),
                    sub[f],
                    low[f],
                    mid[f],
                    high[f],
                    centroid[f],
                    kick[f],
                    glitch[f],
                    tension[f],
                    complexity[f],
                    asymmetry[f],
                    feedback[f],
                    track_seed,
                    int(beat_step[f]),
                    int(glitch_step[f]),
                    phase[f],
                    invert[f],
                    spec_raw[f],
                )
            else:
                win_spec = spec_padded[f : f + 64][::-1]
                spec_tex.write(np.ascontiguousarray(win_spec).tobytes())
                spec_tex.use(location=0)
                prev_tex.use(location=1)

                raw_ch = (float(ch_kick[f]), float(ch_hihat[f]), float(ch_click[f]), float(ch_acid[f]))
                foc_vec = (float(fw[0]), float(fw[1]), float(fw[2]), float(fw[3]))
                foc_ch = (
                    raw_ch[0] * foc_vec[0],
                    raw_ch[1] * foc_vec[1],
                    raw_ch[2] * foc_vec[2],
                    raw_ch[3] * foc_vec[3],
                )

                set_u(prog, "u_time", t_sec)
                set_u(prog, "u_phase", float(phase[f]))
                set_u(prog, "u_bar_phase", float(bar_phase[f]))
                set_u(prog, "u_sub", float(sub[f]))
                set_u(prog, "u_low", float(low[f]))
                set_u(prog, "u_mid", float(mid[f]))
                set_u(prog, "u_high", float(high[f]))
                set_u(prog, "u_kick", float(kick[f]))
                set_u(prog, "u_glitch", float(glitch[f]))
                set_u(prog, "u_tension", float(tension[f]))
                set_u(prog, "u_centroid", float(centroid[f]))

                set_u(prog, "u_scene", (float(sw[0]), float(sw[1]), float(sw[2]), float(sw[3])))
                set_u(prog, "u_variant", float(variant[f]))
                set_u(prog, "u_motif_id", cur_motif)
                set_u(prog, "u_spotlight_id", cur_spot)
                set_u(prog, "u_focus", foc_vec)
                set_u(prog, "u_channels", raw_ch)
                set_u(prog, "u_channels_focused", foc_ch)

                set_u(prog, "u_complexity", float(complexity[f]))
                set_u(prog, "u_asymmetry", float(asymmetry[f]))
                set_u(prog, "u_feedback", float(feedback[f]))
                set_u(prog, "u_invert", float(invert[f]))
                set_u(prog, "u_beat_step", float(beat_step[f]))
                set_u(prog, "u_glitch_step", float(glitch_step[f]))

                # Diskrete Event-Arrays für V2-Motive (Partikel-Kurven, Sichelringe, Nadeln & Tusche-Tropfen)
                set_u_vec4_array(prog, "u_kick_ev", pack_recent_events(kick_ev, kick_eff, t_sec, MAX_KICK_EV, 2.2))
                set_u_vec4_array(prog, "u_hihat_ev", pack_recent_events(hihat_ev, hihat_eff, t_sec, MAX_HIHAT_EV, 0.85))
                set_u_vec4_array(prog, "u_click_ev", pack_recent_events(click_ev, click_eff, t_sec, MAX_CLICK_EV, 3.6))
                set_u_vec4_array(prog, "u_acid_ev", pack_recent_events(acid_ev, acid_eff, t_sec, MAX_ACID_EV, 3.0))

            vao.render(moderngl.TRIANGLE_STRIP)

            if f >= start_frame:
                raw_rgb = target_fbo.read(components=3)
                assert proc.stdin is not None
                proc.stdin.write(raw_rgb)

                done = f - start_frame + 1
                cur_sc = int(scene_id[f])
                cur_var = int(variant[f])
                cur_bar = int(bar_index[f]) if f < len(bar_index) else 0
                m_name = MOTIF_NAMES[cur_motif]
                sp_name, sp_short, _ = SPOTLIGHT_MODES[cur_spot]
                reg_label = (
                    f"{SCENE_NAMES[cur_sc]}#v{cur_var}"
                    if style_id == STYLE_IBPV
                    else f"{m_name}[{sp_short}]"
                )

                w_idx = f // max(1, win_hop)
                nov_val = (
                    float(novelty_w[min(len(novelty_w) - 1, w_idx)])
                    if novelty_w is not None and len(novelty_w) > 0
                    else 0.0
                )
                cur_b_step = int(beat_step[f])
                cur_g_step = int(glitch_step[f])
                now_log = time.perf_counter()

                if reg_label != last_logged_key:
                    emit_log(f"bar #{cur_bar:03d} @{t_sec:6.2f}s -> {reg_label} (d_cos={nov_val:.3f})")
                    last_logged_key = reg_label
                    last_stream_log_t = now_log
                elif invert[f] > 0.5 and (now_log - last_stream_log_t >= 1.0):
                    emit_log(f"strobe @{t_sec:6.2f}s :: 2f polarity invert (d_kick={ch_kick[f]:.2f})")
                    last_stream_log_t = now_log
                elif now_log - last_stream_log_t >= 3.0:
                    el_s = max(now_log - t0, 1e-3)
                    if w_idx != last_win_logged:
                        svd0 = (
                            float(svd_6d[min(len(svd_6d) - 1, w_idx)][0])
                            if svd_6d is not None and len(svd_6d) > 0
                            else 0.0
                        )
                        emit_log(
                            f"npu_tile #{w_idx:04d} bar={cur_bar:03d} :: "
                            f"d_cos={nov_val:.3f} svd1={svd0:+.2f} {reg_label}"
                        )
                    elif cur_b_step > last_b_step:
                        emit_log(
                            f"dsp_kick #{cur_b_step:04d} @{t_sec:6.2f}s :: "
                            f"k={ch_kick[f]:.2f} h={ch_hihat[f]:.2f} c={ch_click[f]:.2f} a={ch_acid[f]:.2f}"
                        )
                    elif cur_g_step > last_g_step:
                        emit_log(
                            f"dsp_focus #{cur_g_step:04d} @{t_sec:6.2f}s :: "
                            f"spot={sp_short} cplx={complexity[f]:.2f}"
                        )
                    else:
                        emit_log(
                            f"x265_pipe f={done}/{n_render} ({100.0 * done / n_render:.1f}%) :: "
                            f"{done / el_s:.2f}fps ahead={tension[f]:.2f}"
                        )
                    last_stream_log_t = now_log
                    last_win_logged = w_idx
                    last_b_step = cur_b_step
                    last_g_step = cur_g_step

                now_t = time.perf_counter()
                if (now_t - last_telem_t >= 0.33) or (done == n_render):
                    last_telem_t = now_t
                    el = now_t - t0
                    cur_fps = done / max(el, 1e-3)
                    eta_m = ((n_render - done) / max(cur_fps, 1e-3)) / 60.0

                    s_row = spec_raw[f].astype(np.float32)
                    s16 = np.mean(s_row.reshape(16, 8), axis=1)
                    s32 = np.mean(s_row.reshape(32, 4), axis=1)
                    spark = "".join(SPARK_CHARS[min(8, max(0, int(v * 8.99)))] for v in s32)

                    t_logits = (
                        [round(float(x), 3) for x in top4_logits[min(len(top4_logits) - 1, w_idx)]]
                        if top4_logits is not None and len(top4_logits) > 0
                        else []
                    )
                    t_svd = (
                        [round(float(x), 3) for x in svd_6d[min(len(svd_6d) - 1, w_idx)]]
                        if svd_6d is not None and len(svd_6d) > 0
                        else []
                    )

                    update_telemetry(
                        stage=f"{res_key.upper()}_{'IBPV' if style_id == STYLE_IBPV else 'MASTER'}",
                        track=audio_path.name,
                        pct=round(100.0 * done / n_render, 2),
                        frame=int(f),
                        done=int(done),
                        total=int(n_render),
                        t_sec=round(t_sec, 2),
                        rfps=round(cur_fps, 2),
                        eta_min=round(eta_m, 1),
                        res=f"{width}x{height}",
                        crf=int(crf),
                        spark=spark,
                        spec16=[round(float(x), 2) for x in s16],
                        env={
                            "rms": round(float(rms[f]), 3),
                            "sub": round(float(sub[f]), 3),
                            "low": round(float(low[f]), 3),
                            "mid": round(float(mid[f]), 3),
                            "air": round(float(high[f]), 3),
                            "cent": round(float(centroid[f]), 3),
                            "kick": round(float(ch_kick[f]), 3),
                            "hihat": round(float(ch_hihat[f]), 3),
                            "click": round(float(ch_click[f]), 3),
                            "acid": round(float(ch_acid[f]), 3),
                            "glitch": round(float(glitch[f]), 3),
                            "ahead": round(float(tension[f]), 3),
                        },
                        npu={
                            "win": int(w_idx),
                            "logits": t_logits,
                            "svd": t_svd,
                            "nov": round(nov_val, 3),
                        },
                        glsl={
                            "regime": reg_label,
                            "motif": m_name,
                            "motif_id": cur_motif,
                            "spotlight": sp_name,
                            "spotlight_short": sp_short,
                            "focus": [round(float(x), 2) for x in fw],
                            "bar": cur_bar,
                            "bpm": round(bpm, 1),
                            "weights": [round(float(x), 2) for x in sw],
                            "cplx": round(float(complexity[f]), 2),
                            "asym": round(float(asymmetry[f]), 3),
                            "fb": round(float(feedback[f]), 3),
                            "seed": round(track_seed, 2),
                            "b_step": cur_b_step,
                            "g_step": cur_g_step,
                            "phase": round(float(phase[f]), 1),
                            "inv": int(invert[f] > 0.5),
                        },
                    )

                if done % 60 == 0 or done == n_render:
                    elapsed = time.perf_counter() - t0
                    rfps = done / max(elapsed, 1e-3)
                    eta_min = ((n_render - done) / max(rfps, 1e-3)) / 60.0
                    pct = 100.0 * done / n_render
                    line = (
                        f"[{done:5d}/{n_render}] {pct:5.1f}% | "
                        f"{rfps:5.1f} FPS | ETA {eta_min:5.1f}m | B{cur_bar:03d} {reg_label:<25}"
                    )
                    status_file = ROOT / "cache" / "render_status.txt"
                    status_file.write_text(
                        f"{audio_path.name}\n{line}\n",
                        encoding="utf-8",
                    )
                    if sys.stdout.isatty():
                        print(f"\r  {line}", end="", flush=True)
                    elif done % 600 == 0 or done == n_render:
                        print(f"  {line}", flush=True)

    finally:
        if proc.stdin:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
        ret = proc.wait()
        vao.release()
        vbo.release()
        prog.release()
        spec_tex.release()
        fbo_a.release()
        fbo_b.release()
        tex_a.release()
        tex_b.release()
        ctx.release()

    print()
    if ret != 0:
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg beendete sich mit Fehlercode {ret}")

    tmp_path.replace(out_path)
    emit_log(f"master: finished {out_path.name[:32]} ({out_path.stat().st_size / 1048576:.0f}MB)")
    total_dt = time.perf_counter() - t0
    size_mb = out_path.stat().st_size / 1048576
    print(f"[OK] Fertig in {total_dt:.1f}s ({size_mb:.1f} MB) -> {out_path}")
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(description="AIM V2 Constructivist & IBPV 60-FPS GPU/HEVC Renderer")
    parser.add_argument("query", nargs="?", default=None, help="Pfad, 'Album/Datei', Teilname oder 'all'")
    parser.add_argument("--res", choices=list(RESOLUTIONS.keys()), default="1080p", help="720p, 1080p oder 4k")
    parser.add_argument("--start", type=float, default=0.0, help="Startzeit in Sekunden")
    parser.add_argument("--duration", type=float, default=0.0, help="Dauer in Sekunden (0 = ganzer Track)")
    parser.add_argument("--crf", type=int, default=19, help="HEVC Qualitätsfaktor (kleiner = schärfer)")
    parser.add_argument("--preset", default="ultrafast", help="x265 Preset (ultrafast, superfast, fast)")
    parser.add_argument("--overwrite", action="store_true", help="Vorhandene Master-Videos überschreiben")
    parser.add_argument("--move-inbox", action="store_true", help="Fertige Tracks inkl. Album-Ordner nach library verschieben")
    parser.add_argument("--play", action="store_true", help="Direkt nach dem Rendern im Vollbild abspielen")
    parser.add_argument("--style", default="1", choices=["1", "2", "constructivist", "ibpv"], help="1=Constructivist V2, 2=IBPV")
    parser.add_argument("--list-motifs", action="store_true", help="Alle 18 benannten Motive & Spotlights auflisten")
    parser.add_argument("--motif", default=None, help="Einzelnes Motiv gezielt erzwingen (z.B. GYRO_SPIKE, FROST_DROPS)")
    parser.add_argument("--motifs", default=None, help="Motiv-Pool für Choreograf ('all', 'v1', 'v2' oder Kommaliste)")
    parser.add_argument("--spotlight", default=None, help="Audio-Fokus erzwingen (z.B. FOCUS_CLICK, DUO_KICK_HIHAT)")
    parser.add_argument("--bars", type=int, default=16, help="Ziel-Blocklänge in Bars für Fokus-/Motivwechsel")
    parser.add_argument("--force-dsp", action="store_true", help="DSP-Blueprint (.npz) neu berechnen")
    parser.add_argument("--force-choreo", action="store_true", help="Choreografie (.choreo.npz) neu berechnen")
    args = parser.parse_args()

    if args.list_motifs:
        print_catalog()
        return

    if not args.query:
        parser.error("Bitte einen Track-Namen/Pfad, 'all' oder '--list-motifs' angeben.")

    is_batch = args.query.strip().lower() == "all"
    if is_batch:
        target_tracks = [p for p, _alb, _rk in iter_audio_entries()]
        if not target_tracks:
            print("Keine Audio-Tracks in music/inbox oder music/library gefunden.")
            sys.exit(1)
    else:
        try:
            resolved_path, _alb = resolve_audio_input(args.query)
            target_tracks = [resolved_path]
        except FileNotFoundError as exc:
            print(exc)
            sys.exit(1)

    rendered_videos = []
    for idx, track in enumerate(target_tracks, start=1):
        if is_batch:
            print(f"\n================ BATCH [{idx}/{len(target_tracks)}]: {track.name} ================")
        try:
            out_video = render_track(
                track,
                res_key=args.res,
                start_sec=args.start,
                duration_sec=args.duration,
                crf=args.crf,
                preset=args.preset,
                style=args.style,
                overwrite=args.overwrite,
                motif_override=args.motif,
                motifs_filter=args.motifs,
                spotlight_override=args.spotlight,
                target_bars=args.bars,
                force_dsp=args.force_dsp,
                force_choreo=args.force_choreo,
            )
            rendered_videos.append(out_video)

            if args.move_inbox and args.start == 0.0 and args.duration == 0.0 and not args.motif:
                moved = move_from_inbox(track)
                if moved != track:
                    print(f"[LIBRARY] Verschoben nach: {moved}")
        except Exception as exc:
            print(f"[FEHLER] Track '{track.name}' fehlgeschlagen: {exc}")
            if not is_batch:
                sys.exit(1)

    if args.play and rendered_videos:
        subprocess.run(
            [
                "mpv",
                "--fs",
                "--vo=dmabuf-wayland",
                "--hwdec=auto",
                "--cursor-autohide=always",
                *(str(v) for v in rendered_videos),
            ],
            check=False,
        )


if __name__ == "__main__":
    main()