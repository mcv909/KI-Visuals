#version 330

in vec2 v_uv;
out vec4 fragColor;

uniform sampler2D u_spec_tex;   // 128 Freq-Bins (X) x 64 History-Frames (Y, y=0 aktuell)
uniform sampler2D u_prev_tex;   // Vorheriger Frame (Ping-Pong Feedback)

uniform vec2  u_res;
uniform float u_time;
uniform float u_phase;
uniform float u_bar_phase;
uniform float u_bpm;

uniform float u_sub;
uniform float u_low;
uniform float u_mid;
uniform float u_high;
uniform float u_kick;
uniform float u_glitch;
uniform float u_tension;
uniform float u_centroid;

uniform vec4  u_scene;
uniform float u_variant;
uniform int   u_motif_id;          // 0..11 = V1-Klassiker, 12..17 = Procrastinatus V2
uniform int   u_spotlight_id;      // 0=ENSEMBLE, 1..4=SINGLE FOCUS, 5..6=DUO
uniform vec4  u_focus;             // (kick, hihat, click, acid) Gewichte in [0..1]
uniform vec4  u_channels;          // Rohe V2-Spuren (kick, hihat, click, acid)
uniform vec4  u_channels_focused;  // Fokus-gewichtete V2-Spuren

uniform float u_seed;
uniform vec3  u_accent;
uniform float u_complexity;
uniform float u_asymmetry;
uniform float u_feedback;
uniform float u_invert;
uniform float u_beat_step;
uniform float u_glitch_step;

// Diskrete Onset-Events: vec4(age_sec, eff_strength, hit_seed, hit_index), age < 0 = frei
uniform vec4  u_kick_ev[8];
uniform vec4  u_hihat_ev[12];
uniform vec4  u_click_ev[32];
uniform vec4  u_acid_ev[8];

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

vec2 hash22(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * vec3(0.1031, 0.1030, 0.0973));
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.xx + p3.yz) * p3.zy);
}

mat2 rot2(float a) {
    float c = cos(a), s = sin(a);
    return mat2(c, -s, s, c);
}

// Fokussierte Arbeitsvariablen für Spotlight-Synchronisation der V1-Motive
float gSub;
float gMid;
float gHigh;
float gKick;
float gGlitch;
float gBeatStep;
float gGlitchStep;
float gPhase;

float specRaw(float freqNorm, float histNorm) {
    return texture(u_spec_tex, vec2(clamp(freqNorm, 0.004, 0.996), clamp(histNorm, 0.008, 0.992))).r;
}

float specBandMask(float freqNorm) {
    if (u_spotlight_id == 0) return 1.0;
    float wLow   = (1.0 - smoothstep(0.12, 0.28, freqNorm)) * u_focus.x;
    float wAcid  = smoothstep(0.10, 0.24, freqNorm) * (1.0 - smoothstep(0.50, 0.68, freqNorm)) * u_focus.w;
    float wClick = smoothstep(0.30, 0.46, freqNorm) * (1.0 - smoothstep(0.72, 0.86, freqNorm)) * u_focus.z;
    float wHat   = smoothstep(0.58, 0.76, freqNorm) * u_focus.y;
    return clamp(max(max(wLow, wAcid), max(wClick, wHat)), 0.0, 1.0);
}

float specAt(float freqNorm, float histNorm) {
    return specRaw(freqNorm, histNorm) * specBandMask(freqNorm);
}

// ============================================================================
// TEIL 1: DIE 12 V1-KLASSIKER (0..11) MIT SPOTLIGHT-ISOLATION
// ============================================================================

// 0..2: SEISMIC_HORIZON (0) | IKEDA_COLUMNS (1) | SONAR_CROSS (2)
float renderVoidScanner(vec2 p, vec2 uv, float px, int varMode) {
    float acc = 0.0;

    if (varMode == 0) {
        float lines = floor(12.0 + 5.0 * u_complexity);
        float row = (p.y + 0.46) / 0.92 * lines;
        float rowId = floor(row);
        if (rowId >= 0.0 && rowId < lines) {
            float hist = rowId / max(lines - 1.0, 1.0);
            float qSteps = 28.0 + 60.0 * (1.0 - gGlitch);
            float xQuant = (gGlitch > 0.35) ? floor(uv.x * qSteps) / qSteps : uv.x;
            float freq = mix(abs(xQuant - 0.5) * 2.0, xQuant, u_asymmetry);
            float amp = specAt(freq, hist * 0.85);
            float localY = fract(row) - 0.5;
            float disp = (amp - 0.14) * (0.55 + 0.95 * gSub + 0.6 * gMid);
            float thickness = 0.032 + 0.06 * amp + 0.04 * gKick;
            float traceLine = smoothstep(thickness + px * lines * 1.4, thickness * 0.3, abs(localY - disp));
            acc += traceLine * step(0.08, amp + 0.22 * (1.0 - hist)) * (1.05 - 0.55 * hist);
        }
    } else if (varMode == 1) {
        float cols = floor(8.0 + 3.0 * u_complexity);
        float colCoord = uv.x * cols;
        float colId = floor(colCoord);
        float colLocal = fract(colCoord);
        float freq = fract(colId / cols + u_seed * 0.07);
        float amp = specAt(freq, abs(uv.y - 0.5) * 0.7);
        float barWidth = 0.10 + 0.68 * amp;
        float inBar = step(0.5 - barWidth * 0.5, colLocal) * step(colLocal, 0.5 + barWidth * 0.5);
        float scanRows = floor(32.0 + 64.0 * hash11(colId + u_seed));
        float rowTick = step(0.32, fract(uv.y * scanRows + floor(gGlitchStep) * 0.25));
        float vMask = step(abs(uv.y - 0.5) * 2.0, amp * (0.85 + 0.45 * gSub));
        acc += inBar * rowTick * vMask * (0.55 + 0.65 * amp);
        acc += smoothstep(px * cols * 1.3, 0.0, colLocal) * 0.20;
    } else {
        float r = length(p);
        float ringSpacing = 6.0 + floor(u_complexity * 2.0);
        float pulseR = fract(r * ringSpacing - floor(gBeatStep) * 0.25 - gSub * 0.35);
        float sonar = smoothstep(px * ringSpacing * 1.8, 0.0, abs(pulseR - 0.5)) * step(r, 0.52 + 0.2 * gSub);
        float waveX = (specAt(uv.x, 0.0) - 0.20) * (0.28 + 0.45 * gMid);
        float osc = smoothstep(px * 2.4, 0.0, abs(p.y - waveX));
        acc += sonar * (0.25 + 0.75 * gKick) + osc * 0.95;
    }

    float crossX = smoothstep(px * 1.8, 0.0, abs(p.x - (u_asymmetry - 0.5) * 0.25));
    float crossY = smoothstep(px * 1.8, 0.0, abs(p.y));
    float ticks  = step(0.82, fract(p.x * 32.0)) * smoothstep(0.014, 0.0, abs(p.y));
    acc += (crossX + crossY) * 0.18 + ticks * (0.25 + 0.75 * gHigh);
    return clamp(acc, 0.0, 1.35);
}

// 3..5: SECTOR_RINGS (3) | POLYGON_IRIS (4) | OPTICAL_ENCODER (5)
float renderRadialMechanics(vec2 p, float px, int varMode) {
    vec2 q = p - vec2((u_asymmetry - 0.5) * 0.18, 0.0);
    float r = length(q);
    float ang = atan(q.y, q.x);

    float metricR = r;
    if (varMode == 1) {
        float sides = 4.0 + 2.0 * mod(floor(u_seed + floor(gBeatStep * 0.25)), 3.0);
        float segA = TAU / sides;
        float rotA = ang + floor(gBeatStep * 0.5) * (PI / sides);
        metricR = r * cos(PI / sides) / max(cos(mod(rotA, segA) - 0.5 * segA), 0.25);
    }

    float rScaled = metricR / (0.16 + 0.12 * gSub + 0.04 * gKick);
    float ringDensity = (varMode == 2) ? (5.5 + 1.4 * u_complexity) : (2.6 + 0.8 * u_complexity);
    float ringCoord = rScaled * ringDensity;
    float ringId = floor(ringCoord);
    float ringFract = fract(ringCoord);

    float h = hash11(ringId * 13.7 + u_seed + gBeatStep * 0.5);
    float dir = (mod(ringId, 2.0) < 0.5) ? 1.0 : -1.0;

    float snapAngle = dir * (
        floor(gBeatStep + h * 8.0) * (PI / 12.0)
        + floor(gGlitchStep * 0.5) * (PI / 24.0) * step(0.5, h)
    );
    snapAngle += dir * gPhase * 0.22 * step(0.65, h);

    float sectors = (varMode == 2)
        ? pow(2.0, floor(5.0 + mod(ringId, 3.0)))
        : pow(2.0, floor(3.0 + mod(ringId + floor(u_complexity), 4.0)));
    float secCoord = ((ang + snapAngle + PI) / TAU) * sectors;
    float secId = floor(secCoord);
    float secFract = fract(secCoord);

    float freqNorm = clamp(ringId / (varMode == 2 ? 28.0 : 18.0), 0.0, 1.0);
    float eVal = specAt(freqNorm, fract(secId / sectors) * 0.35);

    float cellHash = hash21(vec2(ringId + u_seed, secId + floor(gBeatStep * 0.5)));
    float cellOn = step(0.44 - 0.34 * eVal - 0.20 * gKick, cellHash);

    float radialMask = smoothstep(0.06, 0.12, ringFract) * (1.0 - smoothstep(0.72, 0.80, ringFract));
    float gapMask = smoothstep(0.04, 0.10, secFract) * (1.0 - smoothstep(0.86, 0.94, secFract));
    float body = cellOn * radialMask * gapMask * (0.40 + 0.90 * eVal);

    float rim = smoothstep(px * ringDensity * 2.2, 0.0, abs(ringFract - 0.86)) * step(0.35, h + eVal);
    float spoke = smoothstep(px * 2.0, 0.0, abs(sin(ang * 8.0 + snapAngle)) * r)
        * step(metricR, 0.75) * (0.18 + 0.80 * gGlitch);

    return clamp(body + rim * 0.75 + spoke, 0.0, 1.35);
}

// 6..8: QUADTREE_BARCODE (6) | BIT_REGISTER (7) | BAUHAUS_SHEAR (8)
float renderOrthoMatrix(vec2 uv, float px, int varMode) {
    if (varMode == 1) {
        vec2 grid = vec2(floor(8.0 + 4.0 * u_complexity), floor(18.0 + 10.0 * u_complexity));
        vec2 cellId2 = floor(uv * grid);
        vec2 local2 = fract(uv * grid);
        float bankFreq = fract((cellId2.x + cellId2.y * 0.25) / grid.x + u_seed * 0.03);
        float sVal = specAt(bankFreq, (cellId2.y / grid.y) * 0.5);
        float bitRand = hash21(cellId2 + vec2(floor(gGlitchStep), floor(gBeatStep) + u_seed));
        float bitOn = step(0.60 - 0.46 * sVal - 0.22 * gKick, bitRand);
        vec2 pad2 = step(vec2(0.10, 0.16), local2) * step(local2, vec2(0.90, 0.84));
        float frameLine = step(0.96, local2.x) * 0.22;
        return clamp(bitOn * pad2.x * pad2.y * (0.50 + 0.75 * sVal) + frameLine, 0.0, 1.35);
    }

    vec2 workUv = uv;
    if (varMode == 2) {
        vec2 centered = (uv - 0.5) * rot2(PI * 0.25 * (mod(floor(gBeatStep * 0.5), 2.0) * 2.0 - 1.0));
        workUv = fract(centered * (0.85 + 0.25 * gSub) + 0.5);
    }

    vec2 cellMin = vec2(0.0);
    vec2 cellMax = vec2(1.0);
    float seedVal = floor(gBeatStep) * 7.13 + floor(gGlitchStep * 0.35) * 3.71 + u_seed;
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
    float modeHash = hash11(cellId * 2.17 + floor(gGlitchStep * 0.5) + u_seed);

    float pat = 0.0;
    if (modeHash < 0.32) {
        float freq = floor(6.0 + 26.0 * hash11(cellId * 9.1));
        float coord = (modeHash < 0.11) ? localUv.x : ((modeHash < 0.22) ? localUv.y : (localUv.x + localUv.y) * 0.7071);
        float duty = clamp(0.15 + 0.65 * specVal, 0.1, 0.85);
        pat = step(1.0 - duty, fract(coord * freq + floor(gGlitchStep) * 0.25)) * step(0.16, specVal + 0.2 * gMid);
    } else if (modeHash < 0.58) {
        float bandVal = specAt(mix(cellMin.x, cellMax.x, localUv.x), localUv.y * 0.25);
        float barMask = step(0.22, fract(localUv.x * 16.0));
        pat = step(1.0 - bandVal, localUv.y) * barMask * (0.5 + 0.7 * bandVal);
    } else if (modeHash < 0.80) {
        vec2 cBox = abs(localUv - 0.5) * 2.0;
        float boxMax = max(cBox.x, cBox.y);
        float rings = abs(fract(boxMax * (2.0 + floor(4.0 * specVal)) - gPhase * 0.5) - 0.5);
        pat = smoothstep(0.16, 0.04, rings) * step(0.15, specVal + gSub * 0.4);
    } else {
        float gate = step(0.58 - 0.28 * gKick, specVal);
        vec2 padMask = step(vec2(0.12), localUv) * step(localUv, vec2(0.88));
        pat = gate * padMask.x * padMask.y;
    }

    float border = 1.0 - smoothstep(0.0, px * 1.6, min(distEdge.x, distEdge.y));
    return clamp(pat * 0.95 + border * (0.24 + 0.58 * gHigh), 0.0, 1.35);
}

// 9..11: KIFS_FOLD (9) | CIRCUIT_LABYRINTH (10) | DUAL_POLE_MOIRE (11)
float renderInterferenceLattice(vec2 p, float px, int varMode) {
    if (varMode == 2) {
        float spread = 0.22 + 0.24 * gSub;
        vec2 poleA = vec2(cos(gPhase * 0.7 + u_seed), sin(gPhase * 0.5)) * spread;
        vec2 poleB = -poleA + vec2((u_asymmetry - 0.5) * 0.25, 0.0);
        float freq = 28.0 + 38.0 * u_complexity;
        float w1 = sin(length(p - poleA) * freq - gPhase * 2.5);
        float w2 = sin(length(p - poleB) * (freq * 1.04) + floor(gGlitchStep) * 0.6);
        float comb = w1 * w2;
        float lines = smoothstep(0.72 - 0.25 * gKick, 0.92, abs(comb));
        float gridCut = step(0.15, fract((p.x + p.y) * (12.0 + 16.0 * gGlitch)));
        return clamp(lines * (0.45 + 0.75 * gridCut), 0.0, 1.35);
    }

    vec2 z = p * (1.55 - 0.35 * gSub);
    float snapRot = floor(gBeatStep * 0.5) * (PI * 0.25) + (u_asymmetry - 0.5) * 0.8;
    z *= rot2(snapRot);

    float wire = 0.0;
    int folds = int(clamp(2.0 + u_complexity * 0.8, 3.0, 6.0));

    for (int i = 0; i < 6; i++) {
        if (i >= folds) break;
        float fi = float(i);
        float glitchShift = (hash11(fi * 11.3 + floor(gGlitchStep) + u_seed) - 0.5) * 0.28 * step(0.25, gGlitch);
        z = abs(z) - vec2(0.34 + 0.14 * gMid + glitchShift, 0.26 + 0.16 * u_asymmetry - glitchShift);

        if (varMode == 1) {
            z *= rot2(PI * 0.5 * mod(fi + floor(gBeatStep), 4.0));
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
            wire += smoothstep(lineT * 0.9, 0.0, dDiag) * (0.25 + 0.65 * gHigh);
        } else {
            float node = smoothstep(lineT * 3.0, lineT, max(abs(z.x), abs(z.y)) - 0.04 * binVal);
            wire += (1.0 - node) * step(0.45, binVal) * 0.55;
        }
    }

    float moireFreq = 55.0 + 65.0 * u_centroid;
    float m1 = sin((p.x + p.y * 0.35) * moireFreq + gPhase * 2.0);
    float m2 = sin((p.x * 0.35 - p.y) * (moireFreq * 1.03) - gPhase * 1.7);
    float moire = smoothstep(0.82, 0.98, m1 * m2) * (0.14 + 0.42 * gHigh);

    return clamp(wire * 0.62 + moire, 0.0, 1.4);
}

// ============================================================================
// TEIL 2: DIE NEUEN PROCRASTINATUS V2-MOTIVE (12..17)
// ============================================================================

// 12 (DEPTH_TRAIL / v1) & Partikel-Layer für 14 (CRESCENT_PULSE / v5):
// Helle Punkte erscheinen exakt auf Synth-Clicks/HiHats und gleiten in einer
// 3D-Perspektivkurve nach hinten-unten weg, bis sie im Schwarz verschwinden.
vec3 renderDepthTrailLayer(vec2 p, float px, float brightnessScale, bool allowCloseOrb) {
    // 4K Early-Out außerhalb des zentralen 3D-Partikelkegels
    if (abs(p.x) > 0.38 || p.y > 0.25 || p.y < -0.49) {
        return vec3(0.0);
    }

    const vec3 COL_NEAR = vec3(0.84, 0.93, 0.96);
    const vec3 COL_FAR  = vec3(0.32, 0.47, 0.56);
    vec3 col = vec3(0.0);

    bool useHihatFallback = (u_focus.z < 0.05 && u_focus.y > 0.15);
    int maxEv = useHihatFallback ? 12 : 32;

    for (int i = 0; i < 32; i++) {
        if (i >= maxEv) break;
        vec4 ev = useHihatFallback ? u_hihat_ev[i] : u_click_ev[i];
        float age = ev.x;
        float str = ev.y;
        if (age < 0.0) continue;

        float life = useHihatFallback ? 0.85 : (2.75 + 0.75 * ev.z);
        if (age >= life) continue;

        float u = age / life;
        float h1 = ev.z;
        float h2 = hash11(ev.w * 17.31 + u_seed);
        float h3 = hash11(ev.w * 43.17 + h1 * 19.7);

        // Perspektivische 3D-Trajektorie nach hinten-unten
        float persp = 1.0 / (1.0 + 3.4 * u + 4.2 * u * u);
        float curveX = (h1 - 0.5) * 0.23 * persp + sin(u * 3.6 + h2 * TAU) * 0.022 * (1.0 - 0.65 * u);
        float curveY = 0.020 - 0.41 * pow(u, 0.74) + (h2 - 0.5) * 0.08 * persp;
        vec2 cPos = vec2(curveX, curveY);

        // 1) Nahfeld-Orb beim frischen Impuls (wie der große helle Kreis mit dunklem Kern in v1)
        if (allowCloseOrb && i < 3 && age < 0.24 && str > 0.46) {
            float orbEnv = exp(-age * 13.5) * smoothstep(0.42, 0.92, str);
            float rOrb = (0.045 + 0.048 * str) * orbEnv;
            if (rOrb > 0.004) {
                vec2 dOrbVec = p - (cPos + vec2(0.0, 0.008));
                float angOrb = atan(dOrbVec.y, dOrbVec.x);
                float wob = 1.0 + 0.035 * sin(angOrb * 3.0 + h1 * TAU);
                float dOrb = length(dOrbVec) * wob;
                float orbMask = smoothstep(rOrb + px * 3.5, max(0.0, rOrb - px * 2.5), dOrb);
                // Kleiner dunkler Nahfeld-Einschluss im Zentrum wie in Vorlage v1
                vec2 holeOff = vec2(0.006 * (h2 - 0.5), -0.010);
                float dHole = length(dOrbVec - holeOff);
                float holeMask = smoothstep(rOrb * 0.07, rOrb * 0.14, dHole);
                col = max(col, COL_NEAR * orbMask * holeMask * (0.85 + 0.15 * str));
            }
        }

        // 2) Primär-Partikel + 4 deterministische Mikro-Satelliten pro Sound-Hit
        float fade = (1.0 - smoothstep(0.68, 1.0, u)) * (0.35 + 0.65 * str);
        vec3 pCol = mix(COL_FAR, COL_NEAR, clamp(persp * 1.25, 0.0, 1.0));

        vec2 dMain = p - cPos;
        if (dot(dMain, dMain) < 0.018) {
            float rMain = (0.0022 + 0.0072 * str * (0.6 + 0.6 * h3)) * (0.20 + 0.85 * persp);
            float mMain = smoothstep(rMain + px * 1.4, max(0.0, rMain - px * 0.8), length(dMain));
            col = max(col, pCol * mMain * fade);

            float spread = (0.018 + 0.068 * str) * (0.32 + 0.68 * persp);
            for (int s = 0; s < 4; s++) {
                float fs = float(s);
                vec2 rnd = hash22(vec2(ev.w + fs * 13.7, fs * 7.1 + h1 * 31.0));
                float sAng = rnd.x * TAU + age * (0.6 - 0.3 * fs);
                float sRad = spread * (0.30 + 0.85 * rnd.y);
                vec2 sOff = vec2(cos(sAng), sin(sAng) * 1.25 - 0.18 * u) * sRad;
                float rSat = (0.0013 + 0.0034 * rnd.x * str) * (0.18 + 0.82 * persp);
                float mSat = smoothstep(rSat + px * 1.2, max(0.0, rSat - px * 0.6), length(dMain - sOff));
                col = max(col, pCol * mSat * fade * 0.82);
            }
        }
    }

    return col * brightnessScale;
}

// 13 (CRESCENT_SOLO) & 14 (CRESCENT_PULSE / v5):
// Exzentrische Kick-Sichelringe (dehnen sich auf Kick aus & kollabieren wieder nach innen,
// plus weite Schockwellen auf harten Impacts).
vec3 renderCrescentRings(vec2 p, float px, out float innerVoidMask) {
    const vec3 COL_RING = vec3(0.83, 0.92, 0.95);
    vec3 ringCol = vec3(0.0);
    innerVoidMask = 1.0;

    float rCenter = length(p);
    if (rCenter > 1.05) {
        return vec3(0.0);
    }

    for (int i = 0; i < 6; i++) {
        vec4 ev = u_kick_ev[i];
        float age = ev.x;
        float str = ev.y;
        if (age < 0.0) continue;

        bool isShockwave = (str > 0.86 && mod(ev.w, 3.0) < 0.5);
        float life = isShockwave ? 0.95 : (0.68 + 0.42 * str);
        if (age >= life) continue;

        float u = age / life;
        float rOut = 0.0;
        float rIn  = 0.0;
        float alpha = 1.0;

        if (isShockwave) {
            // Harte Sub-Impacts schieben eine Sichel-Schockwelle nach außen
            rOut = mix(0.07, 0.88, pow(u, 0.62));
            float thick = mix(0.075, 0.008, u) * str;
            rIn = max(0.0, rOut - thick);
            alpha = 1.0 - smoothstep(0.68, 1.0, u);
        } else {
            // Standard-Kick (v5): schnelles Aufdehnen nach außen, dann elastischer Kollaps in sich selbst
            float env = (u < 0.24)
                ? sin((u / 0.24) * PI * 0.5)
                : pow(max(0.0, 1.0 - (u - 0.24) / 0.76), 1.45);
            rOut = (0.19 + 0.16 * str) * env;
            float wallRatio = mix(0.75, 0.96, pow(u, 1.25));
            rIn = rOut * wallRatio;
            alpha = smoothstep(0.0, 0.04, u) * smoothstep(1.0, 0.86, u);
        }

        if (rOut < 0.004) continue;

        // Versetzter Innenkreis erzeugt die Sichelform aus v5
        float eccAng = ev.z * TAU + 2.2 + (u - 0.2) * 0.85;
        float maxShift = max(0.0, rOut - rIn);
        vec2 inCenter = vec2(cos(eccAng), sin(eccAng)) * (maxShift * 0.64);

        float aa = px * 2.2;
        float dOut = length(p) - rOut;
        float dIn  = length(p - inCenter) - rIn;

        float outerMask = 1.0 - smoothstep(-aa, aa, dOut);
        float innerHole = smoothstep(-aa, aa, dIn);
        float crescent  = outerMask * innerHole * alpha;

        ringCol = max(ringCol, COL_RING * crescent);
        // Verdeckt dahinterliegende Partikel an der massiven weißen Sichelwand
        innerVoidMask *= (1.0 - crescent * 0.85);
    }

    return ringCol;
}

// Hilfsfunktion für GYRO_SPIKE: Misst die Hochton-/Snare-Energie zu einem historischen Zeitpunkt
float hihatEnergyAt(float ageSec) {
    float h = clamp((ageSec * 60.0 + 0.5) / 64.0, 0.008, 0.985);
    return 0.25 * specRaw(0.65, h)
         + 0.30 * specRaw(0.76, h)
         + 0.35 * specRaw(0.86, h)
         + 0.30 * specRaw(0.96, h);
}

// 15 (GYRO_SPIKE / v2) & 16 (GYRO_SPIKE_INV / v3):
// Im 3D-Raum gekippte, metallisch glänzende Wellenscheibe mit starker Schärfentiefe (Kick)
// + durchgehende, im Zentrum verankerte Einzelstrahlen im 30°-Kegel (Default-Zittern + Takt-Auffächerung).
vec3 renderGyroSpike(vec2 p, float px, bool invMode) {
    // Feste 3D-Hauptachse nach rechts oben (~35.6°) + orthogonale Ellipsen-Hauptachse
    const vec2 N_DIR = vec2(0.8131, 0.5821);
    const vec2 T_DIR = vec2(-0.5821, 0.8131);

    // Kick-Energie aus kontinuierlicher Spur + jüngstem Kick-Onset
    float kEvAmp = 0.0;
    float kRotImpulse = 0.0;
    for (int i = 0; i < 4; i++) {
        vec4 kev = u_kick_ev[i];
        if (kev.x >= 0.0 && kev.x < 1.1) {
            float e = kev.y * exp(-kev.x * 5.2);
            kEvAmp = max(kEvAmp, e);
            kRotImpulse += kev.y * exp(-kev.x * 2.8) * ((kev.z - 0.5) * 1.4);
        }
    }
    float kDrive = clamp(max(u_channels_focused.x, kEvAmp), 0.0, 1.0);
    float subDrive = u_sub * u_focus.x;
    float bodyMass = clamp(0.16 + 0.72 * kDrive + 0.42 * subDrive, 0.0, 1.0);
    if (u_focus.x < 0.05) {
        bodyMass = 0.30;
    }

    // Scheibenmittelpunkt atmet minimal entlang der Achse; alle Strahlen entspringen exakt hier
    vec2 center = vec2(-0.025, -0.018) - N_DIR * (0.024 * kDrive);
    vec2 rel = p - center;
    float along = dot(rel, N_DIR);
    float perp  = dot(rel, T_DIR);

    // 3D-Projektion auf die gekippte Scheibenebene
    float tilt = 0.41 + 0.045 * subDrive - 0.025 * kDrive;
    float discScale = 0.76 + 0.28 * kDrive + 0.10 * subDrive;
    vec2 dp = vec2(perp, along / tilt);
    float r = length(dp) / max(discScale, 0.25);
    float rot = u_phase * (0.12 + 0.25 * u_focus.x) + floor(u_beat_step) * 0.28 * u_focus.x + kRotImpulse;
    float ang = atan(dp.y, dp.x) + rot;

    // Fotografische Schärfentiefe
    float coc = px * 1.6 + 0.068 * smoothstep(0.22, 0.84, r) + 0.048 * smoothstep(0.10, 0.52, abs(along));

    const vec3 BG_LIGHT  = vec3(0.74, 0.81, 0.86);
    const vec3 BG_DARK   = vec3(0.22, 0.30, 0.37);
    const vec3 INK_DARK  = vec3(0.012, 0.022, 0.035);
    const vec3 CHROME_HI = vec3(0.90, 0.95, 0.98);

    float studioGrad = clamp(0.55 + 0.40 * along - 0.22 * perp, 0.0, 1.0);
    vec3 bgCol = mix(BG_DARK, BG_LIGHT, studioGrad);

    float waveFreq = 30.0 + 6.0 * bodyMass;
    float wave = sin(r * waveFreq - kDrive * 3.8 + sin(ang * 2.0) * 0.25);
    float thresh = mix(0.62, -0.28, bodyMass);
    float waveRings = smoothstep(thresh - coc * 7.5, thresh + coc * 7.5, wave);

    float discEnv = 1.0 - smoothstep(0.72 - coc, 0.92 + coc, r);
    float mainTorus = smoothstep(0.24 - coc * 0.5, 0.27 + coc * 0.5, r)
                    * (1.0 - smoothstep(0.54 - coc, 0.68 + coc, r));

    float innerCuts = step(0.18, sin(ang * 3.0 + rot * 0.7) + 0.35 * cos(ang * 5.0 - rot));
    float arcSlot1 = smoothstep(0.082 - px * 2.0, 0.088 + px * 2.0, r)
                   * (1.0 - smoothstep(0.155 - px * 2.5, 0.165 + px * 2.5, r));
    float arcSlot2 = smoothstep(0.205 - coc * 0.25, 0.212 + coc * 0.25, r)
                   * (1.0 - smoothstep(0.224 - coc * 0.25, 0.232 + coc * 0.25, r))
                   * step(0.15, sin(ang * 4.0 - rot * 1.4));

    float aniso = pow(max(0.0, cos(ang - rot - 0.75)), 5.0) + 0.65 * pow(max(0.0, cos(ang - rot + 2.35)), 7.0);
    float specSheen = aniso * smoothstep(0.0, 0.85, -wave) * smoothstep(0.14, 0.35, r) * discEnv;

    vec3 col = bgCol;
    if (!invMode) {
        float darkMask = clamp(mainTorus * (0.55 + 0.45 * bodyMass) + waveRings * discEnv * 0.85, 0.0, 1.0);
        darkMask *= smoothstep(0.072 - px * 2.0, 0.080 + px * 2.0, r);
        float silverTrack = smoothstep(0.155 - coc * 0.2, 0.165 + coc * 0.2, r)
                          * (1.0 - smoothstep(0.245 - coc * 0.3, 0.260 + coc * 0.3, r));
        darkMask = clamp(darkMask - silverTrack * 0.88 + arcSlot1 * (0.35 + 0.65 * innerCuts) + arcSlot2, 0.0, 1.0);

        col = mix(bgCol, INK_DARK, darkMask);
        float eye = 1.0 - smoothstep(0.070 - px * 2.0, 0.076 + px * 2.0, r);
        col = mix(col, CHROME_HI, eye * (0.70 + 0.30 * bodyMass));
        col += vec3(0.45, 0.56, 0.65) * specSheen * (0.45 + 0.55 * bodyMass);
    } else {
        float outerDark = waveRings * smoothstep(0.25, 0.34, r) * discEnv * (0.45 + 0.55 * bodyMass);
        col = mix(bgCol, INK_DARK, clamp(outerDark, 0.0, 1.0));

        float dome = 1.0 - smoothstep(0.26 - coc * 0.3, 0.31 + coc * 0.4, r);
        vec3 domeCol = mix(vec3(0.62, 0.72, 0.79), CHROME_HI, 0.45 + 0.55 * aniso);
        col = mix(col, domeCol, dome);

        float domeSlots = smoothstep(0.078 - px * 2.0, 0.083 + px * 2.0, r)
                        * (1.0 - smoothstep(0.095 - px * 2.0, 0.101 + px * 2.0, r))
                        * step(0.10, sin(ang * 3.0 + rot));
        float outerRimSlot = smoothstep(0.245 - coc * 0.2, 0.255 + coc * 0.2, r)
                           * (1.0 - smoothstep(0.285 - coc * 0.2, 0.300 + coc * 0.2, r));
        col = mix(col, INK_DARK, clamp(domeSlots + outerRimSlot * 0.85, 0.0, 1.0));
        col += CHROME_HI * specSheen * 0.42;
    }

    // --- Durchgehende, zitternde & im Takt auffächernde Einzelstrahlen (max. 30°-Kegel) ---
    float rRay = length(rel);
    const float MAX_HALF_CONE = 0.261799; // +/-15° = 30° maximaler Strahlkegel

    bool useHihat = (u_focus.y > 0.05);
    bool useClick = (!useHihat && u_focus.z > 0.05);
    float cmdDrive = useHihat ? u_channels_focused.y : (useClick ? u_channels_focused.z : 0.0);

    // Vibrations-Frequenz steigt mit der Tonhöhe/Schärfe (26 Hz Grundzittern bis ~58 Hz Hochton-Flimmern)
    float freqDrive = clamp(0.30 + 0.45 * u_centroid + 0.35 * u_high, 0.0, 1.0);
    float vibHz     = mix(26.0, 58.0, freqDrive);
    float vibTick   = floor(u_time * vibHz);
    float idleTick  = floor(u_time * 11.0);
    float syncStep  = (useHihat || useClick) ? floor(u_glitch_step) : floor(u_beat_step * u_focus.x);

    if (rRay > 0.0018 && along > -0.010) {
        float dTheta = atan(perp, along);

        // 4K Early-Out außerhalb des 30°-Kegels
        if (abs(dTheta) < (MAX_HALF_CONE + 0.045)) {
            float rayCore  = 0.0;
            float rayGlint = 0.0;
            float taperRoot = smoothstep(0.0015, 0.016, rRay);
            float aa = px * 1.35 + 0.0012 * smoothstep(0.45, 1.25, rRay);

            // 1) DEFAULT-STRAHL (1 Hauptnadel + 2 feine Fasern): zittert permanent & fächert leicht random auf,
            //    reißt aber bei Musikkommandos im Takt kräftig mit auf.
            for (int f = 0; f < 3; f++) {
                float ff = float(f);
                // Im Ruhemodus blitzen die 2 Nebenfasern unregelmäßig kurz auf und verschwinden wieder
                float idleAlive = (f == 0) ? 1.0 : step(0.32 - 0.30 * cmdDrive, hash11(idleTick * 7.3 + ff * 19.1 + u_seed));
                if (idleAlive < 0.5) continue;

                float rndDrift = (hash11(idleTick * 3.7 + ff * 23.3 + u_seed) - 0.5) * (0.014 + 0.036 * ff);
                float taktJump = (hash11(syncStep * 5.9 + ff * 13.7 + u_seed) - 0.5) * (0.095 * cmdDrive);
                float microVib = (hash11(vibTick * 11.3 + ff * 31.7 + u_seed) - 0.5) * (0.009 + 0.028 * cmdDrive);

                float fAngle = clamp(rndDrift + taktJump + microVib, -MAX_HALF_CONE * 0.90, MAX_HALF_CONE * 0.90);
                float slopeW = (f == 0)
                    ? (0.0022 + 0.0095 * cmdDrive)
                    : (0.0011 + 0.0038 * cmdDrive);
                float halfW = 0.00032 + rRay * slopeW;

                float distSigned = (dTheta - fAngle) * rRay;
                float distAbs = abs(distSigned);
                if (distAbs < halfW + aa * 3.0) {
                    float fAlpha = (f == 0) ? (0.72 + 0.28 * cmdDrive) : (0.42 + 0.55 * cmdDrive);
                    float cMask = smoothstep(halfW + aa, max(0.0, halfW - aa * 0.7), distAbs) * taperRoot * fAlpha;
                    float gMask = smoothstep(halfW + aa * 2.3, halfW + aa * 0.15, distSigned)
                                * smoothstep(halfW - aa * 1.3, halfW + aa * 0.15, distSigned)
                                * taperRoot * fAlpha;
                    rayCore  = max(rayCore, cMask);
                    rayGlint = max(rayGlint, gMask);
                }
            }

            // 2) EINZELNE TAKT-STRAHLEN: erscheinen exakt pro Musikkommando, zittern im Fächer & verschwinden wieder
            if (useHihat || useClick) {
                for (int b = 0; b < 12; b++) {
                    vec4 bev = useHihat ? u_hihat_ev[b] : u_click_ev[b];
                    float age = bev.x;
                    float str = bev.y;
                    if (age < 0.0 || str < 0.06) continue;

                    // Kurze Lebensdauer pro Schlag -> das Strahlen-Aufkommen pulsiert direkt mit der Hit-Dichte
                    float life = 0.085 + 0.27 * str * (0.55 + 0.65 * bev.z);
                    if (age >= life) continue;

                    float u = age / life;
                    float env = smoothstep(0.0, 0.05, u) * pow(1.0 - u, 1.30);

                    // Bei starken Hits (>= 0.52) spaltet sich das Kommando in 2 getrennte Einzelstrahlen auf
                    int subRays = (str > 0.52) ? 2 : 1;
                    for (int s = 0; s < 2; s++) {
                        if (s >= subRays) break;
                        float fs = float(s);
                        float hBase = hash11(bev.w * 17.3 + fs * 41.9 + u_seed);
                        float hOut  = hash11(bev.w * 29.7 + fs * 13.1);

                        // Straffes Kernbündel + gelegentliche Ausreißer-Strahlen bis an die 15°-Kegelgrenze
                        float spreadScale = (hOut > 0.80) ? 0.94 : (0.18 + 0.52 * str);
                        float baseAngle = (hBase - 0.5) * 2.0 * MAX_HALF_CONE * spreadScale;

                        // Takt-Rastung + hochfrequentes Zittern während der Lebensdauer
                        float taktNudge = (hash11(syncStep * 9.1 + bev.w + fs * 7.0) - 0.5) * 0.032 * str;
                        float vibAmp    = (0.008 + 0.026 * str * freqDrive) * (0.4 + 0.6 * env);
                        float rayVib    = (hash11(vibTick * 13.7 + bev.w * 3.1 + fs * 19.0) - 0.5) * vibAmp;

                        float rayAngle = clamp(baseAngle + taktNudge + rayVib, -MAX_HALF_CONE * 0.96, MAX_HALF_CONE * 0.96);
                        float widthVar = 0.45 + 0.85 * hash11(bev.w * 7.7 + fs * 5.3);
                        float halfW = 0.00028 + rRay * (0.0012 + 0.0068 * str * widthVar) * env;

                        float distSigned = (dTheta - rayAngle) * rRay;
                        float distAbs = abs(distSigned);
                        if (distAbs > halfW + aa * 3.0) continue;

                        float rAlpha = (0.55 + 0.45 * str) * smoothstep(1.0, 0.22, u);
                        float cMask = smoothstep(halfW + aa, max(0.0, halfW - aa * 0.7), distAbs) * taperRoot * rAlpha;
                        float gMask = smoothstep(halfW + aa * 2.4, halfW + aa * 0.15, distSigned)
                                    * smoothstep(halfW - aa * 1.3, halfW + aa * 0.15, distSigned)
                                    * taperRoot * rAlpha;

                        rayCore  = max(rayCore, cMask);
                        rayGlint = max(rayGlint, gMask * (0.55 + 0.45 * str));
                    }
                }
            }

            // Hartes Kegel-Limit bei exakt 30° (+/-15°)
            float coneClip = 1.0 - smoothstep(MAX_HALF_CONE - 0.006, MAX_HALF_CONE + 0.004, abs(dTheta));
            rayCore  *= coneClip;
            rayGlint *= coneClip;

            col = mix(col, INK_DARK, clamp(rayCore, 0.0, 1.0));
            col += CHROME_HI * rayGlint * (1.0 - rayCore * 0.45) * 0.82;
        }
    }

    // Feiner Ursprungs-Ankerpunkt direkt im Scheibenauge
    float rootPin = (1.0 - smoothstep(0.0012, 0.009 + 0.008 * cmdDrive, rRay)) * (0.45 + 0.55 * cmdDrive);
    col = mix(col, INK_DARK, clamp(rootPin, 0.0, 0.85));

    return clamp(col, 0.0, 1.0);
}

// 17 (FROST_DROPS / v4):
// Helle Milchglas-Ebene mit stark weichgezeichnetem Polar-/Chladni-Mandala auf Kick
// + messerscharfe, nach oben wegsteigende schwarze Punkte variabler Größe auf Acid & Plucks.
vec3 renderFrostDrops(vec2 p, float px) {
    const vec3 GLASS_BRIGHT = vec3(0.74, 0.80, 0.83);
    const vec3 GLASS_EDGE   = vec3(0.63, 0.70, 0.75);
    const vec3 BLOTCH_COL   = vec3(0.37, 0.46, 0.54);
    const vec3 DROP_INK     = vec3(0.025, 0.032, 0.042);

    float r = length(p);
    float ang = atan(p.y, p.x);

    // 1) Helle Milchglas-Grundfläche
    vec3 bg = mix(GLASS_BRIGHT, GLASS_EDGE, smoothstep(0.18, 0.98, r));

    // 2) Weiche Chladni-/Kreis-Muster hinter Milchglas bei Kicks
    if (u_focus.x > 0.05) {
        float kPulse = u_channels_focused.x * 0.75;
        float kWavePhase = 0.0;
        for (int i = 0; i < 5; i++) {
            vec4 kev = u_kick_ev[i];
            if (kev.x >= 0.0 && kev.x < 1.35) {
                float e = kev.y * exp(-kev.x * 2.9);
                kPulse = max(kPulse, e);
                kWavePhase += kev.x * 3.5 * e;
            }
        }
        float subPresence = clamp(kPulse + 0.38 * u_sub * u_focus.x, 0.0, 1.0);
        if (subPresence > 0.02) {
            float rotA = floor(u_beat_step * 0.25) * (PI / 6.0) + u_seed * 0.1;
            float ring1 = cos(8.0 * (ang + rotA)) * sin(r * 13.5 - kWavePhase - 0.6);
            float ring2 = cos(12.0 * (ang - rotA * 0.7)) * sin(r * 8.8 - kWavePhase * 0.7 + 1.1);
            float mandala = smoothstep(0.05, 0.92, 0.55 * ring1 + 0.55 * ring2);
            // Zentrum frei & hell halten, damit die schwarzen Tropfen maximalen Kontrast haben (wie in v4.jpg)
            float centerClear = smoothstep(0.16, 0.38, r);
            bg = mix(bg, BLOTCH_COL, mandala * centerClear * subPresence * 0.78);
        }
    }

    // 3) Scharfe Vordergrund-Tuschetropfen (4K Bounding-Box Early-Out)
    if (abs(p.x) > 0.48 || abs(p.y) > 0.49) {
        return bg;
    }

    float dropAlpha = 0.0;

    // 3a) Resonante Acid-/Synth-Hits stempeln gekippte 4-Spalten-Punktmatrizen, die nach oben steigen
    if (u_focus.w > 0.05) {
        for (int i = 0; i < 6; i++) {
            vec4 aev = u_acid_ev[i];
            float age = aev.x;
            float str = aev.y;
            if (age < 0.0 || age >= 2.7) continue;

            float u = age / 2.7;
            float rise = age * (0.072 + 0.028 * aev.z);
            vec2 q = (p - vec2((aev.z - 0.5) * 0.06, rise - 0.03)) * rot2(0.28 + 0.48 * aev.z);

            float cellSz = 0.066;
            vec2 cid = floor(q / cellSz + 0.5);
            if (abs(cid.x) <= 2.0 && abs(cid.y) <= 2.0) {
                vec2 hCell = hash22(cid + vec2(aev.w * 7.3, u_seed));
                // Unregelmäßige runde Cluster-Maske + unterschiedliche Punktgrößen
                float clusterR = length(cid * vec2(0.95, 0.85));
                if (clusterR < (1.65 + 0.85 * str) && hCell.x > 0.18) {
                    vec2 local = (q - cid * cellSz);
                    vec2 jitter = (hCell - 0.5) * (cellSz * 0.44);
                    // Nach oben hin leicht auseinanderdriftend
                    jitter.y += u * 0.014 * (hCell.y - 0.5);
                    float d = length(local - jitter);

                    float shrink = (1.0 - 0.62 * smoothstep(0.35, 1.0, u)) * smoothstep(0.0, 0.03, age);
                    float rDot = (0.0030 + 0.0054 * hCell.y * (0.55 + 0.45 * str)) * shrink;
                    float dotM = smoothstep(rDot + px * 1.3, max(0.0, rDot - px * 0.9), d);
                    float fade = 1.0 - smoothstep(0.65, 1.0, u);
                    dropAlpha = max(dropAlpha, dotM * fade);
                }
            }
        }
    }

    // 3b) Perkussive Synth-Clicks / Plucks setzen einzelne & paarweise aufsteigende Tropfen
    if (u_focus.z > 0.05 || (u_focus.w < 0.05 && u_focus.y > 0.15)) {
        bool useHat = (u_focus.z < 0.05);
        int nEv = useHat ? 12 : 22;
        for (int j = 0; j < 22; j++) {
            if (j >= nEv) break;
            vec4 cev = useHat ? u_hihat_ev[j] : u_click_ev[j];
            float age = cev.x;
            float str = cev.y;
            float life = useHat ? 0.85 : 2.35;
            if (age < 0.0 || age >= life) continue;

            float u = age / life;
            vec2 rndA = hash22(vec2(cev.w * 11.7 + u_seed, cev.z * 53.1));
            float angSpawn = rndA.x * TAU;
            float radSpawn = 0.24 * sqrt(rndA.y);
            vec2 basePos = vec2(cos(angSpawn), sin(angSpawn) * 0.88) * radSpawn;

            // Aufwärts-Auftrieb ("tropfen nach oben weg")
            basePos.y += age * (0.105 + 0.055 * cev.z) - 0.04;
            basePos.x += sin(age * 2.4 + rndA.x * TAU) * 0.008;

            vec2 dVec = p - basePos;
            if (dot(dVec, dVec) < 0.006) {
                float shrink = (1.0 - 0.68 * pow(u, 1.2)) * smoothstep(0.0, 0.025, age);
                float r1 = (0.0026 + 0.0062 * str * (0.5 + 0.5 * cev.z)) * shrink;
                float m1 = smoothstep(r1 + px * 1.3, max(0.0, r1 - px * 0.9), length(dVec));

                // Zweiter kleiner Begleittropfen bei stärkeren Plucks
                vec2 pairOff = vec2((rndA.y - 0.5) * 0.045, -0.028 - 0.015 * u);
                float r2 = r1 * 0.56 * step(0.45, str);
                float m2 = smoothstep(r2 + px * 1.2, max(0.0, r2 - px * 0.8), length(dVec - pairOff));

                float fade = 1.0 - smoothstep(0.68, 1.0, u);
                dropAlpha = max(dropAlpha, max(m1, m2) * fade);
            }
        }
    }

    return mix(bg, DROP_INK, clamp(dropAlpha, 0.0, 1.0));
}

// ============================================================================
// HAUPT-DISPATCHER (V1 KLASSIKER + V2 PROCRASTINATUS)
// ============================================================================

void main() {
    vec2 uv = v_uv;
    float aspect = u_res.x / max(u_res.y, 1.0);
    float px = 1.0 / max(u_res.y, 1.0);

    // V2-Motive (12..17): Direkter 3D-/Schärfentiefe-Pfad ohne V1-Feedback-Schlieren
    if (u_motif_id >= 12) {
        vec2 p = (uv - 0.5) * vec2(aspect, 1.0);
        vec3 v2Col = vec3(0.0);

        if (u_motif_id == 12) {
            v2Col = renderDepthTrailLayer(p, px, 1.0, true);
        } else if (u_motif_id == 13) {
            float voidMask = 1.0;
            v2Col = renderCrescentRings(p, px, voidMask);
        } else if (u_motif_id == 14) {
            float voidMask = 1.0;
            vec3 rings = renderCrescentRings(p, px, voidMask);
            vec3 trail = renderDepthTrailLayer(p, px, 0.72, false) * voidMask;
            v2Col = max(rings, trail);
        } else if (u_motif_id == 15) {
            v2Col = renderGyroSpike(p, px, false);
        } else if (u_motif_id == 16) {
            v2Col = renderGyroSpike(p, px, true);
        } else {
            v2Col = renderFrostDrops(p, px);
        }

        fragColor = vec4(clamp(v2Col, 0.0, 1.0), 1.0);
        return;
    }

    // --- V1-Klassiker (0..11) mit Spotlight-Fokus ---
    if (u_spotlight_id == 0) {
        gSub        = u_sub;
        gMid        = u_mid;
        gHigh       = u_high;
        gKick       = u_kick;
        gGlitch     = u_glitch;
        gBeatStep   = u_beat_step;
        gGlitchStep = u_glitch_step;
        gPhase      = u_phase;
    } else {
        gSub        = u_sub * u_focus.x;
        gKick       = u_channels_focused.x;
        gMid        = max(u_channels_focused.w, u_channels_focused.z * 0.75);
        gHigh       = max(u_channels_focused.y, u_channels_focused.z * 0.65);
        gGlitch     = max(u_channels_focused.y, u_channels_focused.z * 0.85);
        gBeatStep   = (u_focus.x > 0.15) ? u_beat_step : floor(u_seed);
        gGlitchStep = (max(u_focus.y, u_focus.z) > 0.15) ? u_glitch_step : floor(u_seed * 0.5);
        float activeDrive = max(max(gKick, gGlitch), gMid);
        gPhase      = u_phase * (0.15 + 0.85 * clamp(u_focus.x + u_focus.w, 0.0, 1.0)) + activeDrive * 0.35;
    }

    // Horizontales Slice-Shearing nur wenn Hochton-/Click-Fokus aktiv ist
    if (gGlitch > 0.32) {
        float bands = floor(16.0 + 48.0 * hash11(floor(gGlitchStep) + u_seed));
        float bandId = floor(uv.y * bands);
        float bandRand = hash21(vec2(bandId, floor(gGlitchStep)));
        if (bandRand > (0.76 - 0.38 * gGlitch)) {
            float shiftX = (hash11(bandId * 3.7 + floor(gGlitchStep)) - 0.5) * 0.11 * gGlitch;
            shiftX = floor(shiftX * 64.0) / 64.0;
            uv.x = fract(uv.x + shiftX);
        }
    }

    vec2 p = (uv - 0.5) * vec2(aspect, 1.0);
    float lum = 0.0;

    if      (u_motif_id == 0)  lum = renderVoidScanner(p, uv, px, 0);
    else if (u_motif_id == 1)  lum = renderVoidScanner(p, uv, px, 1);
    else if (u_motif_id == 2)  lum = renderVoidScanner(p, uv, px, 2);
    else if (u_motif_id == 3)  lum = renderRadialMechanics(p, px, 0);
    else if (u_motif_id == 4)  lum = renderRadialMechanics(p, px, 1);
    else if (u_motif_id == 5)  lum = renderRadialMechanics(p, px, 2);
    else if (u_motif_id == 6)  lum = renderOrthoMatrix(uv, px, 0);
    else if (u_motif_id == 7)  lum = renderOrthoMatrix(uv, px, 1);
    else if (u_motif_id == 8)  lum = renderOrthoMatrix(uv, px, 2);
    else if (u_motif_id == 9)  lum = renderInterferenceLattice(p, px, 0);
    else if (u_motif_id == 10) lum = renderInterferenceLattice(p, px, 1);
    else                       lum = renderInterferenceLattice(p, px, 2);

    vec3 col = vec3(0.95, 0.96, 0.98) * lum;
    float accentTrigger = step(0.68, gGlitch) * step(0.40, u_tension) * clamp(lum, 0.0, 1.0);
    col = mix(col, u_accent * lum * 1.15, accentTrigger * 0.78);

    vec2 fbUv = (v_uv - 0.5) * (1.0 - 0.006 * gSub - 0.004 * gKick) + 0.5;
    vec3 prevCol = texture(u_prev_tex, clamp(fbUv, 0.001, 0.999)).rgb;
    float fbAmt = (u_spotlight_id == 0) ? u_feedback : (u_feedback * 0.72);
    prevCol = max(prevCol - vec3(0.018), vec3(0.0)) * fbAmt;

    vec3 finalCol = clamp(max(col, prevCol), 0.0, 1.0);

    if (u_invert > 0.5) {
        finalCol = vec3(0.96) - finalCol;
    }

    vec2 vigUv = abs(v_uv - 0.5) * 2.0;
    float vig = 1.0 - 0.18 * pow(max(vigUv.x, vigUv.y), 4.0);
    fragColor = vec4(finalCol * vig, 1.0);
}