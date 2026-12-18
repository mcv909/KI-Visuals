#version 330

in vec2 v_uv;
out vec4 fragColor;

uniform sampler2D u_spec_tex;   // 128 Freq-Bins (X) x 64 History-Frames (Y, y=0 aktuell)
uniform sampler2D u_prev_tex;   // Vorheriger Frame (Ping-Pong Feedback)

uniform vec2  u_res;
uniform float u_time;
uniform float u_phase;
uniform float u_sub;
uniform float u_low;
uniform float u_mid;
uniform float u_high;
uniform float u_kick;
uniform float u_glitch;
uniform float u_tension;
uniform float u_centroid;

uniform vec4  u_scene;          // x=VOID_SCANNER, y=RADIAL_MECHANICS, z=ORTHO_MATRIX, w=INTERFERENCE_LATTICE
uniform float u_variant;        // 0.0, 1.0, 2.0 (rotierende Sub-Geometrie pro Szene)
uniform float u_seed;           // Deterministische Track-DNA
uniform vec3  u_accent;         // Chirurgische Akzentfarbe des Tracks
uniform float u_complexity;
uniform float u_asymmetry;
uniform float u_feedback;
uniform float u_invert;
uniform float u_beat_step;
uniform float u_glitch_step;

const float PI  = 3.14159265359;
const float TAU = 6.28318530718;

float hash11(float p) {
    p = fract(p * 0.1031);
    p *= p + 33.33;
    p *= p + p;
    return fract(p);
}

float hash21(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
}

mat2 rot2(float a) {
    float c = cos(a), s = sin(a);
    return mat2(c, -s, s, c);
}

float specAt(float freqNorm, float histNorm) {
    return texture(u_spec_tex, vec2(clamp(freqNorm, 0.004, 0.996), clamp(histNorm, 0.008, 0.992))).r;
}

// 0: VOID_SCANNER (Var 0: Seismische Horizonte | Var 1: Vertikal-Telemetrie | Var 2: Sonar-Oszilloskop)
float renderVoidScanner(vec2 p, vec2 uv, float px, int varMode) {
    float acc = 0.0;

    if (varMode == 0) {
        float lines = floor(12.0 + 5.0 * u_complexity);
        float row = (p.y + 0.46) / 0.92 * lines;
        float rowId = floor(row);
        if (rowId >= 0.0 && rowId < lines) {
            float hist = rowId / max(lines - 1.0, 1.0);
            float qSteps = 28.0 + 60.0 * (1.0 - u_glitch);
            float xQuant = (u_glitch > 0.35) ? floor(uv.x * qSteps) / qSteps : uv.x;
            float freq = mix(abs(xQuant - 0.5) * 2.0, xQuant, u_asymmetry);
            float amp = specAt(freq, hist * 0.85);
            float localY = fract(row) - 0.5;
            float disp = (amp - 0.18) * (0.55 + 0.95 * u_sub + 0.6 * u_mid);
            float thickness = 0.035 + 0.06 * amp + 0.04 * u_kick;
            float traceLine = smoothstep(thickness + px * lines * 1.4, thickness * 0.3, abs(localY - disp));
            acc += traceLine * step(0.10, amp + 0.25 * (1.0 - hist)) * (1.05 - 0.55 * hist);
        }
    } else if (varMode == 1) {
        // Ikeda-inspirierte vertikale Telemetrie-Spalten
        float cols = floor(8.0 + 3.0 * u_complexity);
        float colCoord = uv.x * cols;
        float colId = floor(colCoord);
        float colLocal = fract(colCoord);
        float freq = fract(colId / cols + u_seed * 0.07);
        float amp = specAt(freq, abs(uv.y - 0.5) * 0.7);
        float barWidth = 0.12 + 0.65 * amp;
        float inBar = step(0.5 - barWidth * 0.5, colLocal) * step(colLocal, 0.5 + barWidth * 0.5);
        float scanRows = floor(32.0 + 64.0 * hash11(colId + u_seed));
        float rowTick = step(0.32, fract(uv.y * scanRows + floor(u_glitch_step) * 0.25));
        float vMask = step(abs(uv.y - 0.5) * 2.0, amp * (0.85 + 0.45 * u_sub));
        acc += inBar * rowTick * vMask * (0.55 + 0.65 * amp);
        acc += smoothstep(px * cols * 1.3, 0.0, colLocal) * 0.22;
    } else {
        // Präzisions-Sonar & gekreuzte Wellenform
        float r = length(p);
        float ringSpacing = 6.0 + floor(u_complexity * 2.0);
        float pulseR = fract(r * ringSpacing - floor(u_beat_step) * 0.25 - u_sub * 0.35);
        float sonar = smoothstep(px * ringSpacing * 1.8, 0.0, abs(pulseR - 0.5)) * step(r, 0.52 + 0.2 * u_sub);
        float waveX = (specAt(uv.x, 0.0) - 0.25) * (0.28 + 0.45 * u_mid);
        float osc = smoothstep(px * 2.4, 0.0, abs(p.y - waveX));
        acc += sonar * (0.35 + 0.65 * u_kick) + osc * 0.95;
    }

    float crossX = smoothstep(px * 1.8, 0.0, abs(p.x - (u_asymmetry - 0.5) * 0.25));
    float crossY = smoothstep(px * 1.8, 0.0, abs(p.y));
    float ticks  = step(0.82, fract(p.x * 32.0)) * smoothstep(0.014, 0.0, abs(p.y));
    acc += (crossX + crossY) * 0.20 + ticks * (0.35 + 0.65 * u_high);
    return clamp(acc, 0.0, 1.35);
}

// 1: RADIAL_MECHANICS (Var 0: Sektor-Ringe | Var 1: Polygon-Iris | Var 2: Optische Encoder-Scheibe)
float renderRadialMechanics(vec2 p, float px, int varMode) {
    vec2 q = p - vec2((u_asymmetry - 0.5) * 0.18, 0.0);
    float r = length(q);
    float ang = atan(q.y, q.x);

    float metricR = r;
    if (varMode == 1) {
        // Scharfe 4-, 6- oder 8-eckige Iris-Geometrie
        float sides = 4.0 + 2.0 * mod(floor(u_seed + floor(u_beat_step * 0.25)), 3.0);
        float segA = TAU / sides;
        float rotA = ang + floor(u_beat_step * 0.5) * (PI / sides);
        metricR = r * cos(PI / sides) / max(cos(mod(rotA, segA) - 0.5 * segA), 0.25);
    }

    float rScaled = metricR / (0.16 + 0.12 * u_sub + 0.04 * u_kick);
    float ringDensity = (varMode == 2) ? (5.5 + 1.4 * u_complexity) : (2.6 + 0.8 * u_complexity);
    float ringCoord = rScaled * ringDensity;
    float ringId = floor(ringCoord);
    float ringFract = fract(ringCoord);

    float h = hash11(ringId * 13.7 + u_seed + u_beat_step * 0.5);
    float dir = (mod(ringId, 2.0) < 0.5) ? 1.0 : -1.0;

    float snapAngle = dir * (
        floor(u_beat_step + h * 8.0) * (PI / 12.0)
        + floor(u_glitch_step * 0.5) * (PI / 24.0) * step(0.5, h)
    );
    snapAngle += dir * u_phase * 0.22 * step(0.65, h);

    float sectors = (varMode == 2)
        ? pow(2.0, floor(5.0 + mod(ringId, 3.0)))
        : pow(2.0, floor(3.0 + mod(ringId + floor(u_complexity), 4.0)));
    float secCoord = ((ang + snapAngle + PI) / TAU) * sectors;
    float secId = floor(secCoord);
    float secFract = fract(secCoord);

    float freqNorm = clamp(ringId / (varMode == 2 ? 28.0 : 18.0), 0.0, 1.0);
    float eVal = specAt(freqNorm, fract(secId / sectors) * 0.35);

    float cellHash = hash21(vec2(ringId + u_seed, secId + floor(u_beat_step * 0.5)));
    float cellOn = step(0.42 - 0.32 * eVal - 0.18 * u_kick, cellHash);

    float radialMask = smoothstep(0.06, 0.12, ringFract) * (1.0 - smoothstep(0.72, 0.80, ringFract));
    float gapMask = smoothstep(0.04, 0.10, secFract) * (1.0 - smoothstep(0.86, 0.94, secFract));
    float body = cellOn * radialMask * gapMask * (0.45 + 0.85 * eVal);

    float rim = smoothstep(px * ringDensity * 2.2, 0.0, abs(ringFract - 0.86)) * step(0.35, h + eVal);
    float spoke = smoothstep(px * 2.0, 0.0, abs(sin(ang * 8.0 + snapAngle)) * r)
        * step(metricR, 0.75) * (0.22 + 0.75 * u_glitch);

    return clamp(body + rim * 0.75 + spoke, 0.0, 1.35);
}

// 2: ORTHO_MATRIX (Var 0: Quadtree-Barcodes | Var 1: Ikeda-Bitregister | Var 2: Bauhaus-Diagonal-Scherung)
float renderOrthoMatrix(vec2 uv, float px, int varMode) {
    if (varMode == 1) {
        // Harte binäre Datenregister-Matrix
        vec2 grid = vec2(floor(8.0 + 4.0 * u_complexity), floor(18.0 + 10.0 * u_complexity));
        vec2 cellId2 = floor(uv * grid);
        vec2 local2 = fract(uv * grid);
        float bankFreq = fract((cellId2.x + cellId2.y * 0.25) / grid.x + u_seed * 0.03);
        float sVal = specAt(bankFreq, (cellId2.y / grid.y) * 0.5);
        float bitRand = hash21(cellId2 + vec2(floor(u_glitch_step), floor(u_beat_step) + u_seed));
        float bitOn = step(0.58 - 0.45 * sVal - 0.20 * u_kick, bitRand);
        vec2 pad2 = step(vec2(0.10, 0.16), local2) * step(local2, vec2(0.90, 0.84));
        float frameLine = step(0.96, local2.x) * 0.25;
        return clamp(bitOn * pad2.x * pad2.y * (0.55 + 0.7 * sVal) + frameLine, 0.0, 1.35);
    }

    vec2 workUv = uv;
    if (varMode == 2) {
        // Konstruktivistische 45°-Scherung um Bildmitte
        vec2 centered = (uv - 0.5) * rot2(PI * 0.25 * (mod(floor(u_beat_step * 0.5), 2.0) * 2.0 - 1.0));
        workUv = fract(centered * (0.85 + 0.25 * u_sub) + 0.5);
    }

    vec2 cellMin = vec2(0.0);
    vec2 cellMax = vec2(1.0);
    float seedVal = floor(u_beat_step) * 7.13 + floor(u_glitch_step * 0.35) * 3.71 + u_seed;
    float cellId = 1.0;

    int depth = int(clamp(u_complexity, 2.0, 6.0));
    for (int i = 0; i < 6; i++) {
        if (i >= depth) break;
        float h = hash21(vec2(cellId, seedVal + float(i) * 19.1));
        if (i > 1 && h < (0.26 - 0.15 * u_tension)) break;

        bool splitX = (mod(float(i) + step(0.5, u_asymmetry), 2.0) < 0.5);
        vec2 span = cellMax - cellMin;
        if (span.x > span.y * 1.6) splitX = true;
        if (span.y > span.x * 1.6) splitX = false;

        float ratio = 0.25 + 0.50 * hash11(cellId * 5.3 + seedVal + u_asymmetry * 3.1);
        ratio = floor(ratio * 8.0) / 8.0;

        if (splitX) {
            float cutPos = mix(cellMin.x, cellMax.x, ratio);
            if (workUv.x < cutPos) { cellMax.x = cutPos; cellId = cellId * 2.0; }
            else                   { cellMin.x = cutPos; cellId = cellId * 2.0 + 1.0; }
        } else {
            float cutPos = mix(cellMin.y, cellMax.y, ratio);
            if (workUv.y < cutPos) { cellMax.y = cutPos; cellId = cellId * 2.0 + 0.5; }
            else                   { cellMin.y = cutPos; cellId = cellId * 2.0 + 1.5; }
        }
    }

    vec2 span = max(cellMax - cellMin, vec2(1e-4));
    vec2 localUv = (workUv - cellMin) / span;
    vec2 distEdge = min(workUv - cellMin, cellMax - workUv);

    float freqBin = hash11(cellId * 0.73 + u_seed);
    float specVal = specAt(freqBin, 0.0);
    float modeHash = hash11(cellId * 2.17 + floor(u_glitch_step * 0.5) + u_seed);

    float pat = 0.0;
    if (modeHash < 0.32) {
        float freq = floor(6.0 + 26.0 * hash11(cellId * 9.1));
        float coord = (modeHash < 0.11) ? localUv.x : ((modeHash < 0.22) ? localUv.y : (localUv.x + localUv.y) * 0.7071);
        float duty = clamp(0.15 + 0.65 * specVal, 0.1, 0.85);
        pat = step(1.0 - duty, fract(coord * freq + floor(u_glitch_step) * 0.25)) * step(0.18, specVal + 0.2 * u_mid);
    } else if (modeHash < 0.58) {
        float bandVal = specAt(mix(cellMin.x, cellMax.x, localUv.x), localUv.y * 0.25);
        float barMask = step(0.22, fract(localUv.x * 16.0));
        pat = step(1.0 - bandVal, localUv.y) * barMask * (0.5 + 0.7 * bandVal);
    } else if (modeHash < 0.80) {
        vec2 cBox = abs(localUv - 0.5) * 2.0;
        float boxMax = max(cBox.x, cBox.y);
        float rings = abs(fract(boxMax * (2.0 + floor(4.0 * specVal)) - u_phase * 0.5) - 0.5);
        pat = smoothstep(0.16, 0.04, rings) * step(0.15, specVal + u_sub * 0.4);
    } else {
        float gate = step(0.58 - 0.28 * u_kick, specVal);
        vec2 padMask = step(vec2(0.12), localUv) * step(localUv, vec2(0.88));
        pat = gate * padMask.x * padMask.y;
    }

    float border = 1.0 - smoothstep(0.0, px * 1.6, min(distEdge.x, distEdge.y));
    return clamp(pat * 0.95 + border * (0.28 + 0.55 * u_high), 0.0, 1.35);
}

// 3: INTERFERENCE_LATTICE (Var 0: KIFS-Faltung | Var 1: 90°-Schaltkreis-Labyrinth | Var 2: Dual-Pol-Moiré)
float renderInterferenceLattice(vec2 p, float px, int varMode) {
    if (varMode == 2) {
        // Zwei Sub-Bass-gekoppelte Interferenz-Pole mit hartem 1-Bit-Konturschnitt
        float spread = 0.22 + 0.24 * u_sub;
        vec2 poleA = vec2(cos(u_phase * 0.7 + u_seed), sin(u_phase * 0.5)) * spread;
        vec2 poleB = -poleA + vec2((u_asymmetry - 0.5) * 0.25, 0.0);
        float freq = 28.0 + 38.0 * u_complexity;
        float w1 = sin(length(p - poleA) * freq - u_phase * 2.5);
        float w2 = sin(length(p - poleB) * (freq * 1.04) + floor(u_glitch_step) * 0.6);
        float comb = w1 * w2;
        float lines = smoothstep(0.72 - 0.25 * u_kick, 0.92, abs(comb));
        float gridCut = step(0.15, fract((p.x + p.y) * (12.0 + 16.0 * u_glitch)));
        return clamp(lines * (0.45 + 0.75 * gridCut), 0.0, 1.35);
    }

    vec2 z = p * (1.55 - 0.35 * u_sub);
    float snapRot = floor(u_beat_step * 0.5) * (PI * 0.25) + (u_asymmetry - 0.5) * 0.8;
    z *= rot2(snapRot);

    float wire = 0.0;
    int folds = int(clamp(2.0 + u_complexity * 0.8, 3.0, 6.0));

    for (int i = 0; i < 6; i++) {
        if (i >= folds) break;
        float fi = float(i);
        float glitchShift = (hash11(fi * 11.3 + floor(u_glitch_step) + u_seed) - 0.5) * 0.28 * step(0.25, u_glitch);
        z = abs(z) - vec2(0.34 + 0.14 * u_mid + glitchShift, 0.26 + 0.16 * u_asymmetry - glitchShift);

        if (varMode == 1) {
            // Orthogonale 90°-Schaltkreis-Faltung statt freier Winkel
            z *= rot2(PI * 0.5 * mod(fi + floor(u_beat_step), 4.0));
        } else {
            z *= rot2(0.38 * PI + 0.22 * u_tension + fi * 0.15);
        }
        z *= 1.28;

        float binVal = specAt(fi / 6.0 + 0.08, 0.0);
        float lineT = px * (2.2 + fi * 1.4) * (0.8 + 1.4 * binVal);

        float dAxis = min(abs(z.x), abs(z.y));
        wire += smoothstep(lineT, 0.0, dAxis) * (0.45 + 0.75 * binVal);
        if (varMode == 0) {
            float dDiag = abs(abs(z.x - z.y) - (0.12 + 0.25 * binVal));
            wire += smoothstep(lineT * 0.9, 0.0, dDiag) * (0.25 + 0.65 * u_high);
        } else {
            float node = smoothstep(lineT * 3.0, lineT, max(abs(z.x), abs(z.y)) - 0.04 * binVal);
            wire += (1.0 - node) * step(0.45, binVal) * 0.55;
        }
    }

    float moireFreq = 55.0 + 65.0 * u_centroid;
    float m1 = sin((p.x + p.y * 0.35) * moireFreq + u_phase * 2.0);
    float m2 = sin((p.x * 0.35 - p.y) * (moireFreq * 1.03) - u_phase * 1.7);
    float moire = smoothstep(0.82, 0.98, m1 * m2) * (0.16 + 0.42 * u_tension);

    return clamp(wire * 0.62 + moire, 0.0, 1.4);
}

void main() {
    vec2 uv = v_uv;
    float aspect = u_res.x / max(u_res.y, 1.0);
    float px = 1.0 / max(u_res.y, 1.0);
    int varMode = int(floor(u_variant + 0.5));

    // Hartes horizontales Slice-Shearing auf Mikro-Glitches
    if (u_glitch > 0.30) {
        float bands = floor(16.0 + 48.0 * hash11(floor(u_glitch_step) + u_seed));
        float bandId = floor(uv.y * bands);
        float bandRand = hash21(vec2(bandId, floor(u_glitch_step)));
        if (bandRand > (0.76 - 0.38 * u_glitch)) {
            float shiftX = (hash11(bandId * 3.7 + floor(u_glitch_step)) - 0.5) * 0.11 * u_glitch;
            shiftX = floor(shiftX * 64.0) / 64.0;
            uv.x = fract(uv.x + shiftX);
        }
    }

    vec2 p = (uv - 0.5) * vec2(aspect, 1.0);

    float lum = 0.0;
    if (u_scene.x > 0.01) lum += u_scene.x * renderVoidScanner(p, uv, px, varMode);
    if (u_scene.y > 0.01) lum += u_scene.y * renderRadialMechanics(p, px, varMode);
    if (u_scene.z > 0.01) lum += u_scene.z * renderOrthoMatrix(uv, px, varMode);
    if (u_scene.w > 0.01) lum += u_scene.w * renderInterferenceLattice(p, px, varMode);

    vec3 col = vec3(0.95, 0.96, 0.98) * lum;
    float accentTrigger = step(0.68, u_glitch) * step(0.40, u_tension) * clamp(lum, 0.0, 1.0);
    col = mix(col, u_accent * lum * 1.15, accentTrigger * 0.78);

    vec2 fbUv = (v_uv - 0.5) * (1.0 - 0.006 * u_sub - 0.004 * u_kick) + 0.5;
    vec3 prevCol = texture(u_prev_tex, clamp(fbUv, 0.001, 0.999)).rgb;
    prevCol = max(prevCol - vec3(0.016), vec3(0.0)) * u_feedback;

    vec3 finalCol = clamp(max(col, prevCol), 0.0, 1.0);

    if (u_invert > 0.5) {
        finalCol = vec3(0.96) - finalCol;
    }

    vec2 vigUv = abs(v_uv - 0.5) * 2.0;
    float vig = 1.0 - 0.18 * pow(max(vigUv.x, vigUv.y), 4.0);
    fragColor = vec4(finalCol * vig, 1.0);
}