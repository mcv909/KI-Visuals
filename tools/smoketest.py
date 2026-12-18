#!/usr/bin/env python3
"""Prüft Hailo-10H API, VideoCore VII 4K-EGL-Rendering und die Music-Inbox."""
import os
import shutil
import sys
from pathlib import Path

# Muss vor dem Import von moderngl stehen, damit Mesa auf dem Pi 5 GLSL 330 freigibt
os.environ.setdefault("MESA_GL_VERSION_OVERRIDE", "3.3")
os.environ.setdefault("MESA_GLSL_VERSION_OVERRIDE", "330")

ROOT = Path(__file__).resolve().parent.parent
INBOX = ROOT / "music" / "inbox"
HEF_PATH = Path("/usr/share/hailo-models/resnet_v1_50_h10.hef")

print("=== 1. PYTHON & TOOLS ===")
print(f"Python: {sys.executable} ({sys.version.split()[0]})")
print(f"ffmpeg: {shutil.which('ffmpeg') or 'FEHLT'}")
print(f"mpv:    {shutil.which('mpv') or 'FEHLT'}")

print("\n=== 2. HAILO-10H NPU ===")
vdevice = None
try:
    import hailo_platform as hp
    hef = hp.HEF(str(HEF_PATH))
    in_infos = [(i.name, i.shape) for i in hef.get_input_vstream_infos()]
    out_infos = [(o.name, o.shape) for o in hef.get_output_vstream_infos()]
    vdevice = hp.VDevice()
    print(f"[OK] Hailo-10H erreichbar | create_infer_model={hasattr(vdevice, 'create_infer_model')}")
    print(f"     Modell: {HEF_PATH.name} | In: {in_infos} | Out: {out_infos}")
except Exception as exc:
    print(f"[FEHLER] Hailo-10H: {exc}")
finally:
    if vdevice is not None:
        vdevice.release()

print("\n=== 3. VIDEOCORE VII 4K HEADLESS-OPENGL (EGL) ===")
try:
    import moderngl
    import numpy as np

    ctx = moderngl.create_standalone_context(backend="egl")
    fbo = ctx.simple_framebuffer((3840, 2160))
    fbo.use()
    prog = ctx.program(
        vertex_shader="""
        #version 330
        in vec2 in_vert;
        void main() { gl_Position = vec4(in_vert, 0.0, 1.0); }
        """,
        fragment_shader="""
        #version 330
        out vec4 fragColor;
        void main() { fragColor = vec4(0.9, 0.9, 0.9, 1.0); }
        """,
    )
    vbo = ctx.buffer(np.array([-1, -1, 1, -1, -1, 1, 1, 1], dtype="f4").tobytes())
    vao = ctx.simple_vertex_array(prog, vbo, "in_vert")
    ctx.clear(0.0, 0.0, 0.0, 1.0)
    vao.render(moderngl.TRIANGLE_STRIP)
    px = list(fbo.read(viewport=(1920, 1080, 1, 1), components=4))
    print(f"[OK] GPU: {ctx.info['GL_RENDERER']} | GL: {ctx.info['GL_VERSION']}")
    print(f"     4K-Framebuffer {fbo.size} Test-Pixel RGBA: {px}")
    vao.release()
    vbo.release()
    prog.release()
    fbo.release()
    ctx.release()
except Exception as exc:
    print(f"[FEHLER] ModernGL/EGL: {exc}")

print(f"\n=== 4. INBOX ({INBOX}) ===")
tracks = sorted(p.name for p in INBOX.iterdir() if p.is_file()) if INBOX.exists() else []
print(f"Gefundene Tracks: {len(tracks)}")
for name in tracks:
    print(f"  - {name}")
