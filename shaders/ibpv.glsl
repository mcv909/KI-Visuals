#version 300 es
#ifdef GL_ES
precision highp float;
precision highp int;
#endif

out vec4 fragColor;

uniform vec2 u_res;
uniform float u_time;
uniform vec4 u_scene;
uniform int u_variant;

uniform float u_sub;
uniform float u_low;
uniform float u_mid;
uniform float u_high;
uniform float u_centroid;
uniform float u_kick;
uniform float u_glitch;
uniform float u_tension;

uniform float u_complexity;
uniform float u_asymmetry;
uniform float u_feedback;
uniform float u_seed;
uniform float u_bstep;
uniform float u_gstep;
uniform float u_phase;
uniform float u_invert;

uniform vec4 u_spec0;
uniform vec4 u_spec1;
uniform vec4 u_spec2;
uniform vec4 u_spec3;

const vec3 COL_VOID  = vec3(0.006, 0.008, 0.006);
const vec3 COL_ACID  = vec3(0.600, 1.000, 0.075);
const vec3 COL_DEEP  = vec3(0.110, 0.420, 0.015);
const vec3 COL_AMBER = vec3(1.000, 0.670, 0.060);
const vec3 COL_ICE   = vec3(0.060, 0.860, 1.000);
const vec3 COL_WHITE = vec3(0.960, 1.000, 0.940);

float hash21(vec2 p) {
    p = fract(p * vec2(123.34 + u_seed * 0.01, 456.21));
    p += dot(p, p + 45.32);
    return fract(p.x * p.y);
}

float spec_at(float t) {
    float x = clamp(t, 0.0, 0.999) * 15.0;
    int idx = int(floor(x));
    float f = fract(x);
    float a = 0.0;
    float b = 0.0;
    for (int k = 0; k < 2; k++) {
        int i = min(15, idx + k);
        float v = 0.0;
        if (i < 4) {
            v = (i == 0) ? u_spec0.x : ((i == 1) ? u_spec0.y : ((i == 2) ? u_spec0.z : u_spec0.w));
        } else if (i < 8) {
            v = (i == 4) ? u_spec1.x : ((i == 5) ? u_spec1.y : ((i == 6) ? u_spec1.z : u_spec1.w));
        } else if (i < 12) {
            v = (i == 8) ? u_spec2.x : ((i == 9) ? u_spec2.y : ((i == 10) ? u_spec2.z : u_spec2.w));
        } else {
            v = (i == 12) ? u_spec3.x : ((i == 13) ? u_spec3.y : ((i == 14) ? u_spec3.z : u_spec3.w));
        }
        if (k == 0) a = v; else b = v;
    }
    return mix(a, b, f);
}

// Regime 0: Guggenheim Monolith-Spalt + Scanline-Partikel-Burst (Acid-Green statt Signal-Red)
vec3 regime_monolith(vec2 p, float aspect) {
    float spread = 0.055 + 0.19 * u_sub + 0.07 * u_asymmetry + 0.03 * float(u_variant);
    float asym_shift = (u_asymmetry - 0.5) * 0.08 * sin(u_phase * 0.5);
    float h_lim = 0.42 + 0.46 * clamp(u_sub * 0.7 + u_tension * 0.6, 0.0, 1.0);
    float v_mask = smoothstep(h_lim + 0.08, h_lim - 0.06, abs(p.y));

    float d1 = abs(p.x + spread + asym_shift);
    float d2 = abs(p.x - spread + asym_shift);
    float d = min(d1, d2);

    float core_w = 0.0045 + 0.008 * u_kick;
    float glow = exp(-d * (22.0 - 10.0 * u_sub)) * v_mask;
    float core = smoothstep(core_w * 2.2, core_w * 0.3, d) * v_mask;

    vec3 col = COL_DEEP * (glow * 1.15) + COL_ACID * pow(max(glow, 0.0), 1.65) * 1.25;
    col = mix(col, COL_WHITE, clamp(core, 0.0, 1.0));

    // Horizontale Scan-/Partikel-Bänder & Monolith-Außenkanten bei Transienten
    float burst_gate = clamp(u_glitch * 1.3 + u_kick * 0.75, 0.0, 1.0);
    if (burst_gate > 0.12) {
        float row_n = hash21(vec2(floor(p.y * 54.0), u_gstep + floor(u_time * 18.0)));
        float band = step(1.0 - burst_gate * 0.42, row_n);
        float span = smoothstep(aspect * 0.82, aspect * 0.15, abs(p.x));
        float grain = hash21(floor(p * 110.0) + u_gstep);
        col += mix(COL_ACID, COL_AMBER, step(0.72, row_n)) * band * span * step(0.35, grain) * 0.9;
    }

    float rail_x = aspect * (0.68 + 0.06 * float(u_variant));
    float rail = smoothstep(0.012, 0.002, abs(abs(p.x) - rail_x)) * (0.25 + 0.75 * u_kick);
    col += mix(COL_ACID, COL_WHITE, u_kick) * rail * smoothstep(0.95, 0.75, abs(p.y));
    return col;
}

// Regime 1: Symmetrische Dual-Acid- & Amber-Oszilloskop-Stränge entlang der Vertikalachse
vec3 regime_dual_wave(vec2 p) {
    float y_norm = clamp(abs(p.y) * 1.05, 0.0, 1.0);
    float sp = spec_at(y_norm);
    float sp_hi = spec_at(clamp(y_norm * 0.6 + 0.35, 0.0, 1.0));

    float carrier = sin(p.y * (12.0 + 10.0 * float(u_variant)) - u_phase * 2.2) * (0.04 + 0.16 * sp);
    float micro = sin(p.y * 46.0 + u_time * 14.0) * (0.025 * u_mid + 0.045 * u_glitch);
    float base_off = 0.08 + 0.14 * u_sub;

    float x_target_a = base_off + carrier + micro;
    float x_target_b = base_off * 0.62 - carrier * 0.85 + sp_hi * 0.09;

    float da = abs(abs(p.x) - abs(x_target_a));
    float db = abs(abs(p.x) - abs(x_target_b));

    float strand_a = exp(-da * 38.0) * (0.45 + 0.9 * sp + 0.5 * u_kick);
    float core_a = smoothstep(0.010, 0.002, da);
    float strand_b = exp(-db * 46.0) * (0.30 + 0.85 * sp_hi);

    vec3 col = COL_ACID * strand_a + COL_AMBER * strand_b * 0.95;
    col = mix(col, COL_WHITE, clamp(core_a * (0.55 + 0.45 * u_high), 0.0, 1.0));

    // Horizontale Sprossen zwischen linkem und rechtem Strang im Takt
    float rung_grid = abs(fract(p.y * (7.0 + 3.0 * u_complexity) - u_bstep * 0.25) - 0.5);
    float inside = step(abs(p.x), abs(x_target_a));
    float rung = smoothstep(0.045, 0.008, rung_grid) * inside * (0.2 + 0.65 * u_kick);
    col += COL_ICE * rung * 0.55;
    return col;
}

// Regime 2: Liquid Rorschach / Zell-Matrix (Eis-Cyan, Acid-Grün & Strobe-Weiß Cutouts)
vec3 regime_rorschach(vec2 p) {
    vec2 q = vec2(abs(p.x), p.y) * (1.8 + 0.55 * float(u_variant));
    float t = u_phase * 0.32 + u_seed * 0.1;

    vec2 w1 = vec2(
        sin(q.y * 2.3 + t) + cos(q.x * 1.9 - t * 0.8),
        cos(q.x * 2.1 + t * 0.7) - sin(q.y * 2.7 + u_sub * 2.4)
    );
    q += w1 * (0.38 + 0.35 * u_sub + 0.20 * u_feedback);

    float sp = spec_at(clamp(length(p) * 0.75, 0.0, 1.0));
    float field = sin(q.x * 3.1 + w1.y) * cos(q.y * 3.1 - w1.x) + 0.45 * sin(length(q) * 4.5 - u_phase);
    field += (sp - 0.35) * 0.85 + u_kick * 0.30;

    float cell_outer = smoothstep(0.12, 0.20, field);
    float cell_rim   = smoothstep(0.18, 0.26, field) - smoothstep(0.42, 0.52, field);
    float cell_core  = smoothstep(0.54, 0.64, field);

    vec3 col = COL_ICE * (cell_outer * 0.55);
    col = mix(col, COL_ACID, clamp(cell_rim * 1.15, 0.0, 1.0));
    col = mix(col, COL_WHITE, clamp(cell_core * (0.75 + 0.25 * u_kick), 0.0, 1.0));
    return col;
}

// Regime 3: 3D-Monolith-Gitterrahmen + vollflächige LED-Moiré-Interferenz
vec3 regime_cage_moire(vec2 p, float aspect) {
    float tilt = 0.22 * sin(u_phase * 0.35) + (u_asymmetry - 0.5) * 0.35;
    float cs = cos(tilt * 0.35);
    float sn = sin(tilt * 0.35);
    vec2 rp = mat2(cs, -sn, sn, cs) * p;

    vec3 col = vec3(0.0);
    for (int i = 0; i < 3; i++) {
        float fi = float(i);
        float z = fract(fi * 0.333 + u_phase * 0.09 + u_bstep * 0.03);
        float scale = mix(0.18, 0.92, z);
        vec2 box = vec2(aspect * 0.58, 0.78) * scale;
        vec2 d = abs(rp) - box;
        float edge = abs(max(d.x, d.y));
        float line = smoothstep(0.014, 0.0025, edge) * (1.15 - z * 0.75);
        vec3 e_col = (i == 0) ? COL_ACID : ((i == 1) ? COL_AMBER : COL_ICE);
        col += e_col * line;
    }

    // Vollflächige Moiré-Ringe bei Spannungsaufbau (Lookahead) & Sub-Druck
    float freq = 26.0 + 18.0 * u_complexity + 8.0 * float(u_variant);
    float r1 = length(p - vec2(0.14 * sin(u_phase * 0.6), 0.0));
    float r2 = length(p + vec2(0.14 * sin(u_phase * 0.6), 0.0));
    float moire = sin(r1 * freq - u_phase * 2.0) * sin(r2 * freq + u_phase * 1.5);
    float m_gate = clamp(u_tension * 0.65 + u_sub * 0.45, 0.0, 0.85);
    col += mix(COL_DEEP, COL_ACID, smoothstep(0.2, 0.85, moire)) * max(0.0, moire) * m_gate * 0.65;
    col += COL_WHITE * smoothstep(0.88, 0.98, moire) * u_kick * 0.6;
    return col;
}

void main() {
    float aspect = u_res.x / max(u_res.y, 1.0);

    // Diskretes Guggenheim-LED-Matrix-Raster (skaliert sauber von 720p bis 4K)
    float cols = (u_variant == 0) ? 320.0 : ((u_variant == 1) ? 256.0 : 384.0);
    float rows = floor(cols / aspect);
    vec2 grid_dim = vec2(cols, rows);

    vec2 uv = gl_FragCoord.xy / u_res;
    vec2 grid_pos = uv * grid_dim;
    vec2 cell_id = floor(grid_pos);
    vec2 cell_uv = fract(grid_pos) - 0.5;

    // Authentischer LED-Controller Row-Slip bei Mikro-Glitches
    if (u_glitch > 0.32) {
        float row_rnd = hash21(vec2(cell_id.y, u_gstep));
        if (row_rnd > 0.78) {
            float shift = floor((row_rnd - 0.78) * 90.0 * u_glitch);
            cell_id.x = mod(cell_id.x + shift, cols);
        }
    }

    // Quantisierte Zell-Koordinate [-aspect..+aspect, -1..+1]
    vec2 q_uv = (cell_id + 0.5) / grid_dim;
    vec2 p = vec2((q_uv.x - 0.5) * 2.0 * aspect, (q_uv.y - 0.5) * 2.0);

    vec4 w = u_scene / max(u_scene.x + u_scene.y + u_scene.z + u_scene.w, 0.001);
    vec3 led_rgb = vec3(0.0);

    if (w.x > 0.01) led_rgb += w.x * regime_monolith(p, aspect);
    if (w.y > 0.01) led_rgb += w.y * regime_dual_wave(p);
    if (w.z > 0.01) led_rgb += w.z * regime_rorschach(p);
    if (w.w > 0.01) led_rgb += w.w * regime_cage_moire(p, aspect);

    // Kurzer 2-Frame-Strobe-Blitz auf harten Drops (Acid/White)
    if (u_invert > 0.5) {
        float lum_pre = dot(led_rgb, vec3(0.3, 0.59, 0.11));
        led_rgb = mix(COL_ACID * 0.85 + COL_WHITE * 0.35, COL_VOID, clamp(lum_pre, 0.0, 1.0));
    }

    // Physische LED-Linsen-Maske + Überstrahlungs-Halo in die schwarzen Zwischenräume bei Kicks
    float lum = max(led_rgb.r, max(led_rgb.g, led_rgb.b));
    float dist = length(cell_uv);
    float radius = 0.34 + 0.16 * clamp((lum - 0.55) * 1.4, 0.0, 1.0);
    float diode_mask = smoothstep(radius + 0.07, radius - 0.09, dist);
    float hot_center = smoothstep(0.20, 0.0, dist) * clamp((lum - 0.72) * 1.6, 0.0, 1.0);

    vec3 final_col = mix(COL_VOID, led_rgb, diode_mask);
    final_col += COL_WHITE * hot_center * 0.45;
    final_col = clamp(final_col, 0.0, 1.0);

    fragColor = vec4(final_col, 1.0);
}