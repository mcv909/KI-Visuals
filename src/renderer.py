#!/usr/bin/env python3
"""
Modul 3: Headless EGL/ModernGL Renderer -> FFmpeg HEVC (60 FPS).
Unterstützt Stil (1) CONSTRUCT (procrastinatus.glsl) & Stil (2) IBPV (ibpv.glsl),
flache Album-Ordner, /dev/shm Live-Telemetrie und Wayland-Zero-Copy-Playback.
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

from choreographer import SCENE_NAMES, choreograph_track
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


def set_u(prog: moderngl.Program, name: str, value) -> None:
    if name in prog:
        prog[name].value = value


def build_output_path(
    audio_path: Path,
    res_key: str,
    style_id: str,
    start_sec: float,
    duration_sec: float,
) -> Path:
    is_slice = start_sec > 0.0 or duration_sec > 0.0
    slice_tag = f"_{int(start_sec)}s-{int(start_sec + duration_sec)}s" if is_slice else "_FULL"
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
) -> Path:
    audio_path, _album = resolve_audio_input(str(track_input))
    style_id = normalize_style(style)
    RENDERS.mkdir(parents=True, exist_ok=True)

    expected_out = build_output_path(audio_path, res_key, style_id, start_sec, duration_sec)
    if expected_out.exists() and not overwrite and start_sec == 0.0 and duration_sec == 0.0:
        print(f"[SKIP] Master existiert bereits: {expected_out.name} (--overwrite zum Neu-Rendern)")
        return expected_out

    npz_path = analyze_track(audio_path, force=False)
    choreo_path = choreograph_track(npz_path, force=False)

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

    slice_tag = (
        f"_{int(actual_start)}s-{int(actual_start + actual_dur)}s"
        if (start_frame > 0 or end_frame < total_frames)
        else "_FULL"
    )
    out_name = render_filename(audio_path.stem, res_key, style_id, slice_tag)
    out_path = RENDERS / out_name
    tmp_path = RENDERS / out_name.replace(".mp4", ".part.mp4")

    frag_src = load_shader_source(style_id)
    style_tag = "IBPV" if style_id == STYLE_IBPV else "CONSTRUCT"

    print(f"\n=== RENDER START [{style_tag}]: {audio_path.name} ===")
    print(
        f"Auflösung: {width}x{height} @ {fps} FPS | "
        f"Abschnitt: {actual_start:.1f}s .. {actual_start + actual_dur:.1f}s ({n_render} Frames)"
    )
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

    spec_u8 = np.clip(audio_data["spec_128"].astype(np.float32) * 255.0, 0, 255).astype(np.uint8)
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

    sub = audio_data["sub_pressure"]
    low = audio_data["low_pulse"]
    mid = audio_data["acid_mid"]
    high = audio_data["high_air"]
    kick = audio_data["kick_gate"]
    glitch = audio_data["micro_glitch"]
    tension = audio_data["lookahead_tension"]
    centroid = audio_data["spectral_centroid"]

    scene_w = choreo_data["scene_weights"]
    scene_id = choreo_data["scene_id"]
    variant = choreo_data["variant"]
    complexity = choreo_data["complexity"]
    asymmetry = choreo_data["asymmetry"]
    feedback = choreo_data["feedback"]
    beat_step = choreo_data["beat_step"]
    glitch_step = choreo_data["glitch_step"]
    phase = choreo_data["phase"]
    invert = choreo_data["invert_strobe"]
    rms = audio_data["rms"]
    spec_raw = audio_data["spec_128"]
    win_hop = int(choreo_data.get("win_hop", 30))
    top4_logits = choreo_data.get("top4_logits")
    svd_6d = choreo_data.get("svd_6d")
    novelty_w = choreo_data.get("novelty_w")

    emit_log(f"v3d_egl[{style_tag}]: {width}x{height}@{fps} -> libx265(crf={crf}) pipe opened")
    last_telem_t = 0.0
    last_logged_scene = -1
    last_stream_log_t = time.perf_counter()
    last_win_logged = -1
    last_b_step = -1
    last_g_step = -1

    warmup_start = max(0, start_frame - 30)
    t0 = time.perf_counter()
    ping = True

    try:
        for f in range(warmup_start, end_frame):
            target_fbo = fbo_a if ping else fbo_b
            prev_tex = tex_b if ping else tex_a
            ping = not ping

            target_fbo.use()
            sw = scene_w[f]

            if style_id == STYLE_IBPV:
                bind_ibpv_uniforms(
                    prog,
                    width,
                    height,
                    f / fps,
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

                set_u(prog, "u_time", float(f / fps))
                set_u(prog, "u_phase", float(phase[f]))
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
                set_u(prog, "u_complexity", float(complexity[f]))
                set_u(prog, "u_asymmetry", float(asymmetry[f]))
                set_u(prog, "u_feedback", float(feedback[f]))
                set_u(prog, "u_invert", float(invert[f]))
                set_u(prog, "u_beat_step", float(beat_step[f]))
                set_u(prog, "u_glitch_step", float(glitch_step[f]))

            vao.render(moderngl.TRIANGLE_STRIP)

            if f >= start_frame:
                raw_rgb = target_fbo.read(components=3)
                assert proc.stdin is not None
                proc.stdin.write(raw_rgb)

                done = f - start_frame + 1
                cur_sc = int(scene_id[f])
                cur_var = int(variant[f])
                w_idx = f // max(1, win_hop)
                nov_val = (
                    float(novelty_w[min(len(novelty_w) - 1, w_idx)])
                    if novelty_w is not None and len(novelty_w) > 0
                    else 0.0
                )
                cur_b_step = int(beat_step[f])
                cur_g_step = int(glitch_step[f])
                now_log = time.perf_counter()

                if cur_sc != last_logged_scene:
                    emit_log(f"cut @{f / fps:6.2f}s -> {SCENE_NAMES[cur_sc]}#v{cur_var} (d_cos={nov_val:.3f})")
                    last_logged_scene = cur_sc
                    last_stream_log_t = now_log
                elif invert[f] > 0.5 and (now_log - last_stream_log_t >= 1.0):
                    emit_log(f"strobe @{f / fps:6.2f}s :: 2f polarity invert (d_kick={kick[f]:.2f})")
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
                            f"npu_tile #{w_idx:04d} @{f / fps:6.2f}s :: "
                            f"d_cos={nov_val:.3f} svd1={svd0:+.2f} asym={asymmetry[f]:.2f}"
                        )
                    elif cur_b_step > last_b_step:
                        emit_log(
                            f"dsp_kick #{cur_b_step:04d} @{f / fps:6.2f}s :: "
                            f"sub={sub[f]:.2f} d_kick={kick[f]:.2f} fb={feedback[f]:.2f}"
                        )
                    elif cur_g_step > last_g_step:
                        emit_log(
                            f"dsp_shear #{cur_g_step:04d} @{f / fps:6.2f}s :: "
                            f"d_glitch={glitch[f]:.2f} cplx={complexity[f]:.2f}"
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
                        t_sec=round(f / fps, 2),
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
                            "kick": round(float(kick[f]), 3),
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
                            "regime": f"{SCENE_NAMES[cur_sc]}#v{cur_var}",
                            "weights": [round(float(x), 2) for x in sw],
                            "cplx": round(float(complexity[f]), 2),
                            "asym": round(float(asymmetry[f]), 3),
                            "fb": round(float(feedback[f]), 3),
                            "seed": round(track_seed, 2),
                            "b_step": int(beat_step[f]),
                            "g_step": int(glitch_step[f]),
                            "phase": round(float(phase[f]), 1),
                            "inv": int(invert[f] > 0.5),
                        },
                    )

                if done % 60 == 0 or done == n_render:
                    elapsed = time.perf_counter() - t0
                    rfps = done / max(elapsed, 1e-3)
                    eta_min = ((n_render - done) / max(rfps, 1e-3)) / 60.0
                    pct = 100.0 * done / n_render
                    reg_label = f"{SCENE_NAMES[int(scene_id[f])]}#v{int(variant[f])}"
                    line = (
                        f"[{done:5d}/{n_render}] {pct:5.1f}% | "
                        f"{rfps:5.1f} FPS | ETA {eta_min:5.1f}m | {reg_label:<23}"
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
    parser = argparse.ArgumentParser(description="AIM Constructivist & IBPV 60-FPS GPU/HEVC Renderer")
    parser.add_argument("query", help="Pfad, 'Album/Datei', Teilname (z.B. 'Chatter') oder 'all'")
    parser.add_argument("--res", choices=list(RESOLUTIONS.keys()), default="1080p", help="720p, 1080p oder 4k")
    parser.add_argument("--start", type=float, default=0.0, help="Startzeit in Sekunden")
    parser.add_argument("--duration", type=float, default=0.0, help="Dauer in Sekunden (0 = ganzer Track)")
    parser.add_argument("--crf", type=int, default=19, help="HEVC Qualitätsfaktor (kleiner = schärfer)")
    parser.add_argument("--preset", default="ultrafast", help="x265 Preset (ultrafast, superfast, fast)")
    parser.add_argument("--overwrite", action="store_true", help="Vorhandene Master-Videos überschreiben")
    parser.add_argument("--move-inbox", action="store_true", help="Fertige Tracks inkl. Album-Ordner nach library verschieben")
    parser.add_argument("--play", action="store_true", help="Direkt nach dem Rendern im Vollbild abspielen")
    parser.add_argument("--style", default="1", choices=["1", "2", "constructivist", "ibpv"], help="1=Constructivist, 2=IBPV")
    args = parser.parse_args()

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
            )
            rendered_videos.append(out_video)

            if args.move_inbox and args.start == 0.0 and args.duration == 0.0:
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