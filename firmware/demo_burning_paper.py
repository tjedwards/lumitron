"""demo_burning_paper.py -- Holes Burning Through Paper (coordinator scene)."""

import gc
import math
import random

try:
    from array import array
except ImportError:
    from uarray import array

import lumitron_run

TITLE = "BURNING PAPER"
BRIGHTNESS = 0.14
FRAME_MS = 25

HDR_PEAK = 220
PAUSE_BETWEEN_S = 0.35
CYCLE_MODES = ("multi_merge", "normal", "low_oxygen")
_ADJ = ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1))


def _lerp_rgb(c1, c2, t):
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def _map_flame(r, g, b, flame):
    if flame == "blue":
        return b, g, r
    if flame == "emerald":
        return g, r, b
    if flame == "arcane":
        return r, b, (r * 3 + g * 2) // 5
    return r, g, b


def _put_lut(buf, i, c, s, flame):
    r, g, b = _map_flame(c[0], c[1], c[2], flame)
    r = int(r * s + 0.5)
    g = int(g * s + 0.5)
    b = int(b * s + 0.5)
    o = i * 3
    buf[o] = 255 if r > 255 else r
    buf[o + 1] = 255 if g > 255 else g
    buf[o + 2] = 255 if b > 255 else b


def _build_luts(flame):
    """Precompute 32-step sRGB LUTs (packed 96-byte bytearrays) for both O2 modes."""
    n = 32
    out = {}
    for btype in ("normal", "low_oxygen"):
        low = btype == "low_oxygen"
        ign = bytearray(n * 3)
        emb = bytearray(n * 3)
        flm = bytearray(n * 3)
        sco = bytearray(n * 3)
        for i in range(n):
            t = i / (n - 1)
            # Ignition core
            if low:
                if t > 0.65:
                    c = _lerp_rgb((255, 75, 0), (255, 160, 20), (t - 0.65) / 0.35)
                elif t > 0.30:
                    c = _lerp_rgb((180, 15, 0), (255, 75, 0), (t - 0.30) / 0.35)
                else:
                    c = _lerp_rgb((60, 2, 0), (180, 15, 0), t / 0.30)
            else:
                if t > 0.65:
                    c = _lerp_rgb((255, 195, 20), (255, 255, 220), (t - 0.65) / 0.35)
                elif t > 0.30:
                    c = _lerp_rgb((255, 65, 0), (255, 195, 20), (t - 0.30) / 0.35)
                else:
                    c = _lerp_rgb((70, 5, 0), (255, 65, 0), t / 0.30)
            _put_lut(ign, i, c, t ** 0.55 if t > 0.0 else 0.0, flame)

            # Inner smoldering ember rim
            s_emb = t ** 0.60 if t > 0.0 else 0.0
            if low:
                if t < 0.40:
                    c = _lerp_rgb((45, 2, 0), (145, 8, 0), t / 0.40)
                    s_emb *= 0.88
                elif t < 0.80:
                    c = _lerp_rgb((145, 8, 0), (225, 24, 0), (t - 0.40) / 0.40)
                else:
                    c = _lerp_rgb((225, 24, 0), (255, 75, 0), (t - 0.80) / 0.20)
                    s_emb = 1.0
            else:
                if t < 0.35:
                    c = _lerp_rgb((50, 3, 0), (150, 12, 0), t / 0.35)
                    s_emb *= 0.84
                elif t < 0.75:
                    c = _lerp_rgb((150, 12, 0), (245, 45, 0), (t - 0.35) / 0.40)
                    s_emb *= 0.96
                else:
                    c = _lerp_rgb((245, 45, 0), (255, 130, 0), (t - 0.75) / 0.25)
                    s_emb = 1.0
            _put_lut(emb, i, c, s_emb, flame)

            # Active flame front
            if low:
                if t < 0.30:
                    c = _lerp_rgb((255, 140, 10), (255, 75, 0), t / 0.30)
                elif t < 0.75:
                    c = _lerp_rgb((255, 75, 0), (200, 20, 0), (t - 0.30) / 0.45)
                else:
                    c = _lerp_rgb((200, 20, 0), (140, 10, 0), (t - 0.75) / 0.25)
            else:
                if t < 0.22:
                    c = _lerp_rgb((255, 245, 120), (255, 185, 10), t / 0.22)
                elif t < 0.68:
                    c = _lerp_rgb((255, 185, 10), (255, 60, 0), (t - 0.22) / 0.46)
                else:
                    c = _lerp_rgb((255, 60, 0), (180, 18, 0), (t - 0.68) / 0.32)
            _put_lut(flm, i, c, 1.0, flame)

            # Outer scorch halo
            falloff = (1.0 - t) * (1.0 - t)
            c = _lerp_rgb((125, 14, 0), (35, 2, 0), t) if low else _lerp_rgb((145, 26, 0), (40, 3, 0), t)
            _put_lut(sco, i, c, (falloff ** 0.48) * 0.72 if falloff > 0.0 else 0.0, flame)

        out[btype] = (ign, emb, flm, sco)
    return out


class _Hole:
    __slots__ = (
        "cx", "cy", "low", "delay", "started", "finished", "age", "radius",
        "sparks", "ignite_dur", "burn_speed", "w_inner", "w_flame", "w_scorch",
        "harmonics", "max_jag", "dists", "jags", "sin5s", "cos5s", "max_reach",
        "cols", "rows", "size_scale",
    )

    def __init__(self, cx, cy, cols, rows, size_scale, low=False, delay=0.0):
        self.cx = float(cx)
        self.cy = float(cy)
        self.cols = cols
        self.rows = rows
        self.size_scale = size_scale
        self.low = low
        self.delay = float(delay)
        self.started = False
        self.finished = False
        self.age = 0.0
        self.radius = 0.0
        self.sparks = []

        uni = random.uniform
        if low:
            self.ignite_dur = uni(0.95, 1.35)
            self.burn_speed = uni(6.8, 9.5) * size_scale
            self.w_inner = 1.90 * size_scale
            self.w_flame = 1.40 * size_scale
            self.w_scorch = 1.10 * size_scale
        else:
            self.ignite_dur = uni(0.75, 1.05)
            self.burn_speed = uni(11.5, 15.0) * size_scale
            self.w_inner = 1.65 * size_scale
            self.w_flame = 1.50 * size_scale
            self.w_scorch = 1.00 * size_scale

        tau = 6.283185307179586
        harmonics = (
            (2, uni(0.12, 0.18), uni(0.0, tau)),
            (3, uni(0.08, 0.14), uni(0.0, tau)),
            (5, uni(0.05, 0.10), uni(0.0, tau)),
            (7, uni(0.03, 0.07), uni(0.0, tau)),
            (9, uni(0.02, 0.05), uni(0.0, tau)),
        )
        self.harmonics = harmonics
        self.max_jag = 1.0 + sum(a for _, a, _ in harmonics)

        n = cols * rows
        dists = array("f", [0.0] * n)
        jags = array("f", [0.0] * n)
        sin5s = array("f", [0.0] * n)
        cos5s = array("f", [0.0] * n)
        sqrt = math.sqrt
        atan2 = math.atan2
        sin = math.sin
        cos = math.cos
        max_dist = 0.0
        p = 0
        for y in range(rows):
            dy = y - self.cy
            for x in range(cols):
                dx = x - self.cx
                d = sqrt(dx * dx + dy * dy)
                ang = atan2(dy, dx)
                jag = 1.0
                for freq, amp, phase in harmonics:
                    jag += amp * cos(freq * ang + phase)
                a5 = 5.0 * ang
                dists[p] = d
                jags[p] = jag
                sin5s[p] = sin(a5)
                cos5s[p] = cos(a5)
                if d > max_dist:
                    max_dist = d
                p += 1
        self.dists = dists
        self.jags = jags
        self.sin5s = sin5s
        self.cos5s = cos5s
        self.max_reach = max_dist + 5.0 * size_scale

    def update(self, dt, sparks_on, spawn_sparks=True):
        if self.delay > 0.0:
            self.delay -= dt
            return
        self.started = True
        self.age += dt
        ss = self.size_scale
        if self.age < self.ignite_dur:
            self.radius = (0.25 + 0.55 * (self.age / self.ignite_dur)) * ss
        else:
            self.radius = 0.80 * ss + (self.age - self.ignite_dur) * self.burn_speed
            if self.radius > self.max_reach:
                self.finished = True
            if sparks_on and spawn_sparks:
                max_s = 5 if self.low else 8
                chance = 0.22 if self.low else 0.30
                if len(self.sparks) < max_s and random.random() < chance:
                    uni = random.uniform
                    ang = uni(0.0, 6.283185307179586)
                    jag = 1.0
                    cos = math.cos
                    for freq, amp, phase in self.harmonics:
                        jag += amp * cos(freq * ang + phase)
                    r_edge = self.radius * jag
                    ca = cos(ang)
                    sa = math.sin(ang)
                    sx = self.cx + ca * r_edge
                    sy = self.cy + sa * r_edge
                    if 0.0 <= sx < self.cols and 0.0 <= sy < self.rows:
                        vx = ca * uni(0.4, 1.4)
                        vy = sa * uni(0.4, 1.4) + uni(0.3, 0.9)
                        self.sparks.append([sx, sy, vx, vy, 255.0])

        if self.sparks:
            alive = []
            decay = (240.0 if self.low else 300.0) * dt
            cols = self.cols
            rows = self.rows
            for sp in self.sparks:
                sp[0] += sp[2] * dt
                sp[1] += sp[3] * dt
                sp[4] -= decay
                if 0.0 <= sp[0] < cols and 0.0 <= sp[1] < rows and sp[4] > 20.0:
                    alive.append(sp)
            self.sparks = alive


def _spawn_sheet(mode, cols, rows, size_scale):
    uni = random.uniform
    holes = []
    if mode == "normal":
        holes.append(_Hole(uni(cols * 0.25, cols * 0.75), uni(rows * 0.25, rows * 0.75),
                           cols, rows, size_scale, low=False))
    elif mode == "low_oxygen":
        holes.append(_Hole(uni(cols * 0.20, cols * 0.80), uni(rows * 0.20, rows * 0.80),
                           cols, rows, size_scale, low=True))
    else:
        if random.random() < 0.35:
            holes.append(_Hole(cols * 0.22, rows * 0.25, cols, rows, size_scale, low=True, delay=0.0))
            holes.append(_Hole(cols * 0.78, rows * 0.30, cols, rows, size_scale, low=True, delay=uni(0.3, 0.6)))
            holes.append(_Hole(cols * 0.50, rows * 0.75, cols, rows, size_scale, low=True, delay=uni(0.6, 1.0)))
        else:
            if random.random() < 0.50:
                c1 = (uni(cols * 0.18, cols * 0.38), uni(rows * 0.20, rows * 0.40))
                c2 = (uni(cols * 0.62, cols * 0.82), uni(rows * 0.60, rows * 0.80))
            else:
                c1 = (uni(cols * 0.18, cols * 0.38), uni(rows * 0.60, rows * 0.80))
                c2 = (uni(cols * 0.62, cols * 0.82), uni(rows * 0.20, rows * 0.40))
            holes.append(_Hole(c1[0], c1[1], cols, rows, size_scale, low=True, delay=0.0))
            holes.append(_Hole(c2[0], c2[1], cols, rows, size_scale,
                               low=(random.random() < 0.70), delay=uni(0.40, 0.85)))
    return holes, bytearray(cols * rows)


def _render_sheet(fb, cols, rows, size_scale, holes, void_mask, luts, flame, sparks_on):
    hole_data = []
    cos = math.cos
    sin = math.sin
    for h in holes:
        if not h.started:
            continue
        igniting = h.age < h.ignite_dur
        if igniting:
            frac = h.age / h.ignite_dur
            sigma = 0.45 + 0.35 * frac
            inv_2sig2 = -0.5 / (sigma * sigma)
            ign_scale = 0.35 + 0.65 * frac
            max_r = sigma * 2.6
            ct = 1.0
            st = 0.0
        else:
            t5 = 5.0 * h.age
            ct = cos(t5)
            st = sin(t5)
            inv_2sig2 = 0.0
            ign_scale = 0.0
            max_r = h.radius * h.max_jag + h.w_flame + h.w_scorch + 0.3
        hl = luts["low_oxygen" if h.low else "normal"]
        hole_data.append((
            h.dists, h.jags, h.sin5s, h.cos5s, hl[0], hl[1], hl[2], hl[3],
            h.radius, h.w_inner, h.w_flame, h.w_flame + h.w_scorch,
            h.low, igniting, inv_2sig2, ign_scale, ct, st, max_r,
            31.0 / h.w_inner, 31.0 / h.w_flame, 31.0 / h.w_scorch,
        ))

    n = cols * rows
    exp = math.exp
    rim_band = 0.48 * size_scale
    rim_spots = []
    hdr = []
    void_count = 0

    for p in range(n):
        o = p * 3
        if void_mask[p]:
            void_count += 1
            fb[o] = 0
            fb[o + 1] = 0
            fb[o + 2] = 0
            continue

        is_void = False
        ar = 0
        ag = 0
        ab = 0
        on_rim = False
        rim_low = False
        ign_peak = 0.0
        ign_low = False

        for hd in hole_data:
            (dists, jags, sin5s, cos5s, l_ign, l_emb, l_flm, l_sco,
             radius, w_inner, w_flame, w_outer,
             is_low, igniting, inv_2sig2, ign_scale, ct, st, max_r,
             inv_in, inv_fl, inv_sc) = hd

            dist = dists[p]
            if dist > max_r:
                continue

            if igniting:
                inten = exp(dist * dist * inv_2sig2)
                if inten < 0.05:
                    continue
                eff = inten * ign_scale
                if eff > 1.0:
                    eff = 1.0
                lo = int(eff * 31.0) * 3
                ar += l_ign[lo]
                ag += l_ign[lo + 1]
                ab += l_ign[lo + 2]
                if eff > ign_peak:
                    ign_peak = eff
                    ign_low = is_low
            else:
                r_edge = radius * jags[p] + 0.16 * (sin5s[p] * ct - cos5s[p] * st)
                delta = dist - r_edge
                if delta < -w_inner:
                    is_void = True
                    if delta < -w_inner - 0.20:
                        void_mask[p] = 1
                    break
                elif delta < 0.0:
                    if -delta <= rim_band:
                        on_rim = True
                        rim_low = is_low
                    li = int((delta + w_inner) * inv_in)
                    if li < 0:
                        li = 0
                    elif li > 31:
                        li = 31
                    lo = li * 3
                    ar += l_emb[lo]
                    ag += l_emb[lo + 1]
                    ab += l_emb[lo + 2]
                elif delta <= w_flame:
                    if delta <= rim_band:
                        on_rim = True
                        rim_low = is_low
                    li = int(delta * inv_fl)
                    if li > 31:
                        li = 31
                    lo = li * 3
                    ar += l_flm[lo]
                    ag += l_flm[lo + 1]
                    ab += l_flm[lo + 2]
                elif delta <= w_outer:
                    li = int((delta - w_flame) * inv_sc)
                    if li > 31:
                        li = 31
                    lo = li * 3
                    ar += l_sco[lo]
                    ag += l_sco[lo + 1]
                    ab += l_sco[lo + 2]

        if is_void or (ar == 0 and ag == 0 and ab == 0):
            fb[o] = 0
            fb[o + 1] = 0
            fb[o + 2] = 0
        else:
            fb[o] = 255 if ar > 255 else ar
            fb[o + 1] = 255 if ag > 255 else ag
            fb[o + 2] = 255 if ab > 255 else ab
            if on_rim:
                rim_spots.append((p, rim_low))
            elif ign_peak > 0.72:
                gs = ((ign_peak - 0.72) / 0.28) * (HDR_PEAK * 0.78 / 255.0)
                if ign_low:
                    hr, hg, hb = _map_flame(int(255 * gs), int(145 * gs), int(35 * gs), flame)
                else:
                    hr, hg, hb = _map_flame(int(255 * gs), int(235 * gs), int(105 * gs), flame)
                hdr.append((p, hr, hg, hb))

    # HDR incandescent rim flares + 1-pixel rim-hugging shoulders
    if rim_spots:
        n_rim = len(rim_spots)
        rim_set = set(item[0] for item in rim_spots)
        max_emb = max(4, int(10 * size_scale + 0.5))
        count = min(max_emb, max(2, n_rim // 6))
        pk = HDR_PEAK / 255.0
        rint = random.randint
        rnd = random.random
        uni = random.uniform
        for _ in range(count):
            ep, e_low = rim_spots[rint(0, n_rim - 1)]
            flick = uni(0.75, 1.0) * pk
            if e_low:
                if rnd() < 0.45:
                    er, eg, eb = int(255 * flick), int(200 * flick), int(68 * flick)
                else:
                    er, eg, eb = int(255 * flick), int(145 * flick), int(14 * flick)
            else:
                if rnd() < 0.50:
                    er, eg, eb = int(255 * flick), int(240 * flick), int(125 * flick)
                else:
                    er, eg, eb = int(255 * flick), int(205 * flick), int(24 * flick)
            hr, hg, hb = _map_flame(er, eg, eb, flame)
            hdr.append((ep, hr, hg, hb))

            if rnd() < 0.65:
                ex = ep % cols
                ey = ep // cols
                adj = []
                for dx, dy in _ADJ:
                    nx = ex + dx
                    ny = ey + dy
                    if 0 <= nx < cols and 0 <= ny < rows:
                        np_i = ny * cols + nx
                        if np_i in rim_set:
                            adj.append(np_i)
                if adj:
                    sp_n = adj[rint(0, len(adj) - 1)]
                    s2 = flick * uni(0.38, 0.52)
                    if e_low:
                        sr, sg, sb = int(255 * s2), int(120 * s2), int(10 * s2)
                    else:
                        sr, sg, sb = int(255 * s2), int(190 * s2), int(22 * s2)
                    hr, hg, hb = _map_flame(sr, sg, sb, flame)
                    hdr.append((sp_n, hr, hg, hb))

    # Airborne sparks (SDR in fb + HDR pop)
    if sparks_on:
        pk = HDR_PEAK / 255.0
        for h in holes:
            for sp in h.sparks:
                sx = int(sp[0] + 0.5)
                sy = int(sp[1] + 0.5)
                if 0 <= sx < cols and 0 <= sy < rows:
                    heat = sp[4] / 255.0
                    p = sy * cols + sx
                    o = p * 3
                    if h.low:
                        c = _lerp_rgb((210, 20, 0), (255, 130, 20), heat)
                        sp_b = 0.15 + (pk - 0.15) * (heat ** 1.65)
                        hr = int(255 * sp_b)
                        hg = int((70 + 135 * heat * heat) * sp_b)
                        hb = int((6 + 60 * heat * heat) * sp_b)
                    else:
                        c = _lerp_rgb((255, 50, 0), (255, 240, 140), heat)
                        sp_b = 0.15 + (pk - 0.15) * (heat ** 1.65)
                        hr = int(255 * sp_b)
                        hg = int((155 + 90 * heat) * sp_b)
                        hb = int((14 + 105 * heat * heat) * sp_b)
                    fr, fg, fb_c = _map_flame(c[0], c[1], c[2], flame)
                    fb[o] = 255 if fb[o] + fr > 255 else fb[o] + fr
                    fb[o + 1] = 255 if fb[o + 1] + fg > 255 else fb[o + 1] + fg
                    fb[o + 2] = 255 if fb[o + 2] + fb_c > 255 else fb[o + 2] + fb_c
                    hr, hg, hb = _map_flame(hr, hg, hb, flame)
                    hdr.append((p, hr, hg, hb))

    return hdr, void_count >= n


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb
    size_scale = max(0.55, min(1.5, math.sqrt(cols * cols + rows * rows) / 37.44))

    ctx.out.hue_guard = True

    cur_mode = ctx.param("mode", "cycle")
    cur_flame = ctx.param("flame", "fire")
    luts = _build_luts(cur_flame)
    cycle_idx = 0

    def next_sheet(mode_opt):
        nonlocal cycle_idx
        if mode_opt == "cycle":
            m = CYCLE_MODES[cycle_idx % len(CYCLE_MODES)]
            cycle_idx += 1
        elif mode_opt in CYCLE_MODES:
            m = mode_opt
        else:
            m = "normal"
        gc.collect()
        return _spawn_sheet(m, cols, rows, size_scale)

    holes, void_mask = next_sheet(cur_mode)
    # Pre-warm first sheet so initial frames & thumbnails show an active glowing burn front
    for _ in range(17):
        for h in holes:
            h.update(0.05, True)

    all_void = False
    pause_rem = 0.0
    last_ms = ctx.now_ms()

    while True:
        now = ctx.now_ms()
        dt_ms = now - last_ms
        last_ms = now
        if dt_ms <= 0:
            dt_ms = FRAME_MS
        elif dt_ms > 100:
            dt_ms = 100

        mode_opt = ctx.param("mode", "cycle")
        flame_opt = ctx.param("flame", "fire")
        sparks_on = bool(ctx.param("sparks", True))
        speed = float(ctx.param("speed", 1.0))
        if speed < 0.2:
            speed = 0.2
        elif speed > 4.0:
            speed = 4.0

        if flame_opt != cur_flame:
            cur_flame = flame_opt
            luts = _build_luts(cur_flame)

        if mode_opt != cur_mode:
            cur_mode = mode_opt
            pause_rem = 0.0
            all_void = False
            holes, void_mask = next_sheet(cur_mode)

        dt = (dt_ms / 1000.0) * speed

        if pause_rem > 0.0:
            pause_rem -= dt
            ctx.out.clear()
            ctx.out.hdr = []
            if pause_rem <= 0.0:
                all_void = False
                holes, void_mask = next_sheet(cur_mode)
        else:
            all_done = True
            any_sparks = False
            for h in holes:
                h.update(dt, sparks_on, spawn_sparks=not all_void)
                if not h.finished:
                    all_done = False
                if h.sparks:
                    any_sparks = True
            if all_done or (all_void and not any_sparks):
                ctx.out.clear()
                ctx.out.hdr = []
                pause_rem = PAUSE_BETWEEN_S
            else:
                hdr, all_void = _render_sheet(
                    fb, cols, rows, size_scale, holes, void_mask, luts, cur_flame, sparks_on
                )
                ctx.out.hdr = hdr

        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
