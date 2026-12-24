#!/usr/bin/env python3
"""
AIM // (2) IBPV SHADER LOADER & UNIFORM BRIDGE
Synchronisiert den GLSL-Header mit procrastinatus.glsl und übergibt alle Audio-/NPU-Uniforms.
"""
import numpy as np
from library import SHADERS, STYLE_IBPV, normalize_style


def load_shader_source(style: str = "1") -> str:
    base_src = (SHADERS / "procrastinatus.glsl").read_text(encoding="utf-8")
    if normalize_style(style) != STYLE_IBPV:
        return base_src

    ibpv_raw = (SHADERS / "ibpv.glsl").read_text(encoding="utf-8")
    ver_line = next(
        (ln for ln in base_src.splitlines() if ln.strip().startswith("#version")),
        "#version 300 es",
    )
    body = [ln for ln in ibpv_raw.splitlines() if not ln.strip().startswith("#version")]
    return ver_line + "\n" + "\n".join(body)


def _set_u(prog, name: str, value) -> None:
    if name in prog:
        prog[name].value = value


def bind_ibpv_uniforms(
    prog,
    width: int,
    height: int,
    t_sec: float,
    scene_weights,
    variant: int,
    sub: float,
    low: float,
    mid: float,
    high: float,
    centroid: float,
    kick: float,
    glitch: float,
    tension: float,
    complexity: float,
    asymmetry: float,
    feedback: float,
    seed: float,
    bstep: int,
    gstep: int,
    phase: float,
    invert: float,
    spec_row_128,
) -> None:
    s16 = np.mean(np.asarray(spec_row_128, dtype=np.float32).reshape(16, 8), axis=1)
    sw = [float(x) for x in scene_weights]

    _set_u(prog, "u_res", (float(width), float(height)))
    _set_u(prog, "u_time", float(t_sec))
    _set_u(prog, "u_scene", (sw[0], sw[1], sw[2], sw[3]))
    _set_u(prog, "u_variant", int(variant))

    _set_u(prog, "u_sub", float(sub))
    _set_u(prog, "u_low", float(low))
    _set_u(prog, "u_mid", float(mid))
    _set_u(prog, "u_high", float(high))
    _set_u(prog, "u_centroid", float(centroid))
    _set_u(prog, "u_kick", float(kick))
    _set_u(prog, "u_glitch", float(glitch))
    _set_u(prog, "u_tension", float(tension))

    _set_u(prog, "u_complexity", float(complexity))
    _set_u(prog, "u_asymmetry", float(asymmetry))
    _set_u(prog, "u_feedback", float(feedback))
    _set_u(prog, "u_seed", float(seed))
    _set_u(prog, "u_bstep", float(bstep))
    _set_u(prog, "u_gstep", float(gstep))
    _set_u(prog, "u_phase", float(phase))
    _set_u(prog, "u_invert", float(invert))

    _set_u(prog, "u_spec0", tuple(float(x) for x in s16[0:4]))
    _set_u(prog, "u_spec1", tuple(float(x) for x in s16[4:8]))
    _set_u(prog, "u_spec2", tuple(float(x) for x in s16[8:12]))
    _set_u(prog, "u_spec3", tuple(float(x) for x in s16[12:16]))