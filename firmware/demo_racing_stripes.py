"""demo_racing_stripes.py -- Layered 3-Color Racing Stripes Canvas (coordinator scene)."""

import math
import random

try:
    from array import array
except ImportError:
    from uarray import array

import lumitron_run

TITLE = "RACING STRIPES"
BRIGHTNESS = 0.12
FRAME_MS = 25

_HDR_PEAK = 155
_PAUSE_S = 0.12

# 18 curated 3-color heritage liveries, packed as 18 * 9 RGB bytes
_CURATED_RGB = (
    b"\x12\x48\x2a\xd2\xa8\x3e\xeb\xe6\xda"  # 0  British Racing & Ivory
    b"\x73\xa2\xca\xe0\x74\x2e\x18\x26\x48"  # 1  Gulf Classic Heritage
    b"\x10\x24\x5c\x44\x8e\xcc\xc0\x24\x2c"  # 2  Martini Classic Heritage
    b"\x30\x38\x40\xc0\x72\x36\xe2\xda\xca"  # 3  Porsche Slate & Cognac
    b"\x16\x44\x9e\xe0\xe4\xe8\xd0\x5c\x2a"  # 4  Alpine Sapphire & Birch
    b"\x14\x30\x7c\xea\xe8\xe2\xb6\x26\x2e"  # 5  Shelby Wimbledon Heritage
    b"\xb4\x22\x26\xd4\xac\x36\xea\xe8\xe1"  # 6  Lotus Gold Leaf
    b"\x1a\x2a\x42\x70\x9e\xbc\xd4\xe0\xe8"  # 7  Nordic Slate & Ice
    b"\xb6\x5e\x3e\xda\xae\x6c\x2e\x62\x5c"  # 8  Desert Dune & Terracotta
    b"\x18\x2c\x58\x60\x80\xac\xca\x94\x3a"  # 9  Japanese Indigo & Ochre
    b"\x3a\x24\x1a\xac\x6c\x3a\xe8\xda\xc0"  # 10 Espresso & Warm Cream
    b"\x22\x44\x2c\xbc\x6c\x24\xd4\xa8\x3a"  # 11 Autumn Forest & Amber
    b"\x24\x2a\x32\x8a\x92\x9c\xe0\xe4\xea"  # 12 Monochrome Titanium
    b"\x2a\x2c\x32\x9e\x24\x2e\xd8\xda\xde"  # 13 Charcoal & Ruby Accent
    b"\x52\x76\x5c\xd4\xb6\x80\x2a\x3e\x34"  # 14 Botanical Sage & Sand
    b"\x3e\x24\x40\xa6\x5e\x6c\xe0\xb2\x9e"  # 15 Twilight Heather & Plum
    b"\x34\x44\x2a\xb2\x58\x34\xe6\xde\xca"  # 16 Tuscan Olive & Siena
    b"\x12\x20\x4a\xe8\xe6\xe0\xba\x26\x2c"  # 17 Nautical Regatta
)
_NUM_CURATED = 18
_MONO_IDX = (12, 13, 7)

# 32 integer direction vectors: 0..3 cardinal, 4..31 diagonal
_DIRS = (
    (1, 0), (-1, 0), (0, 1), (0, -1),
    (1, 1), (-1, 1), (1, -1), (-1, -1),
    (2, 1), (-2, 1), (2, -1), (-2, -1),
    (1, 2), (-1, 2), (1, -2), (-1, -2),
    (2, 3), (-2, 3), (2, -3), (-2, -3),
    (3, 2), (-3, 2), (3, -2), (-3, -2),
    (3, 1), (-3, 1), (3, -1), (-3, -1),
    (1, 3), (-1, 3), (1, -3), (-1, -3),
)


def _hsv_rgb(h, s, v):
    h6 = (h % 1.0) * 6.0
    i = int(h6)
    f = h6 - i
    p = v * (1.0 - s)
    q = v * (1.0 - f * s)
    t = v * (1.0 - (1.0 - f) * s)
    i %= 6
    if i == 0:
        r, g, b = v, t, p
    elif i == 1:
        r, g, b = q, v, p
    elif i == 2:
        r, g, b = p, v, t
    elif i == 3:
        r, g, b = p, q, v
    elif i == 4:
        r, g, b = t, p, v
    else:
        r, g, b = v, p, q
    return float(int(r * 255.0)), float(int(g * 255.0)), float(int(b * 255.0))


def _curated(idx):
    o = idx * 9
    p = _CURATED_RGB
    c1 = (float(p[o]), float(p[o + 1]), float(p[o + 2]))
    c2 = (float(p[o + 3]), float(p[o + 4]), float(p[o + 5]))
    c3 = (float(p[o + 6]), float(p[o + 7]), float(p[o + 8]))
    if random.random() < 0.5:
        return c3, c2, c1
    return c1, c2, c3


def _algo_palette(vivid):
    base_h = random.random()
    if vivid:
        mode = random.randint(0, 2)
        if mode == 0:
            sp = random.uniform(0.06, 0.12)
            return (
                _hsv_rgb(base_h - sp, 0.92, 0.95),
                _hsv_rgb(base_h, 0.85, 1.0),
                _hsv_rgb(base_h + sp, 0.92, 0.90),
            )
        if mode == 1:
            return (
                _hsv_rgb(base_h, 0.95, 0.92),
                _hsv_rgb(base_h + 0.08, 0.35, 1.0),
                _hsv_rgb(base_h + 0.48, 0.95, 0.95),
            )
        return (
            _hsv_rgb(base_h, 0.95, 0.92),
            _hsv_rgb(base_h + 0.33, 0.90, 0.96),
            _hsv_rgb(base_h + 0.66, 0.95, 0.92),
        )

    mode = random.randint(0, 2)
    if mode == 0:
        sp = random.uniform(0.04, 0.08)
        sat = random.uniform(0.48, 0.70)
        return (
            _hsv_rgb(base_h - sp, sat, random.uniform(0.68, 0.85)),
            _hsv_rgb(base_h, sat * 0.90, random.uniform(0.78, 0.92)),
            _hsv_rgb(base_h + sp, sat * 0.80, random.uniform(0.70, 0.88)),
        )
    if mode == 1:
        sat = random.uniform(0.38, 0.62)
        return (
            _hsv_rgb(base_h, sat * 1.10, random.uniform(0.35, 0.48)),
            _hsv_rgb(base_h, sat, random.uniform(0.66, 0.78)),
            _hsv_rgb(base_h, sat * 0.50, random.uniform(0.88, 0.95)),
        )
    sat = random.uniform(0.40, 0.60)
    ah = base_h + (0.08, -0.08, 0.42)[random.randint(0, 2)]
    return (
        _hsv_rgb(base_h, sat * 0.90, random.uniform(0.30, 0.45)),
        _hsv_rgb(base_h, sat * 0.50, random.uniform(0.75, 0.88)),
        _hsv_rgb(ah, sat * 1.15, random.uniform(0.75, 0.90)),
    )


def _pick_palette(pal_opt):
    if pal_opt == "heritage":
        return _curated(random.randint(0, _NUM_CURATED - 1))
    if pal_opt == "vivid":
        return _algo_palette(True)
    if pal_opt == "gulf":
        return _curated(1)
    if pal_opt == "martini":
        return _curated(2)
    if pal_opt == "british":
        return _curated(0)
    if pal_opt == "monochrome":
        return _curated(_MONO_IDX[random.randint(0, 2)])
    if random.random() < 0.55:
        return _curated(random.randint(0, _NUM_CURATED - 1))
    return _algo_palette(False)


def _pick_dir(dir_opt):
    if dir_opt == "cardinal":
        return _DIRS[random.randint(0, 3)]
    if dir_opt == "diagonal":
        return _DIRS[random.randint(4, 31)]
    return _DIRS[random.randint(0, 31)]


def _step_fade(cr, cg, cb, fb, n, decay):
    o = 0
    for p in range(n):
        r = cr[p]
        g = cg[p]
        b = cb[p]
        if r > 0.0 or g > 0.0 or b > 0.0:
            r *= decay
            g *= decay
            b *= decay
            if r < 0.6:
                r = 0.0
            if g < 0.6:
                g = 0.0
            if b < 0.6:
                b = 0.0
            cr[p] = r
            cg[p] = g
            cb[p] = b
            fb[o] = int(r)
            fb[o + 1] = int(g)
            fb[o + 2] = int(b)
        else:
            fb[o] = 0
            fb[o + 1] = 0
            fb[o + 2] = 0
        o += 3


def _step_sweep(
    cr, cg, cb, fb, cols, rows, dy_rows, wx_cols, sx_cols,
    ux, uy, w_half, stripe_w, s_head, s_head_lead,
    do_flare, flare_len, inv_flare_len, decay,
    c1r, c1g, c1b, c2r, c2g, c2b, c3r, c3g, c3b,
):
    hdr = []
    hdr_scale = _HDR_PEAK / 255.0
    p = 0
    o = 0
    for y in range(rows):
        wy = dy_rows[y] * ux
        sy = dy_rows[y] * uy
        for x in range(cols):
            r = cr[p]
            g = cg[p]
            b = cb[p]
            if r > 0.0 or g > 0.0 or b > 0.0:
                r *= decay
                g *= decay
                b *= decay
                if r < 0.6:
                    r = 0.0
                if g < 0.6:
                    g = 0.0
                if b < 0.6:
                    b = 0.0

            w = wx_cols[x] + wy
            if -w_half <= w <= w_half:
                s = sx_cols[x] + sy
                if s <= s_head:
                    if w < -stripe_w:
                        r, g, b = c1r, c1g, c1b
                    elif w <= stripe_w:
                        r, g, b = c2r, c2g, c2b
                    else:
                        r, g, b = c3r, c3g, c3b

                cr[p] = r
                cg[p] = g
                cb[p] = b

                if do_flare and s <= s_head_lead:
                    dist = s_head - s
                    if dist < 0.0:
                        dist = -dist
                    if dist < flare_len:
                        fk = 1.0 - dist * inv_flare_len
                        boost = 120.0 * fk
                        dr = r + boost
                        dg = g + boost
                        db = b + boost
                        if dr > 255.0:
                            dr = 255.0
                        if dg > 255.0:
                            dg = 255.0
                        if db > 255.0:
                            db = 255.0
                        fb[o] = int(dr)
                        fb[o + 1] = int(dg)
                        fb[o + 2] = int(db)
                        if fk > 0.35:
                            hs = fk * hdr_scale
                            hdr.append((p, int(dr * hs), int(dg * hs), int(db * hs)))
                        p += 1
                        o += 3
                        continue
            else:
                cr[p] = r
                cg[p] = g
                cb[p] = b

            fb[o] = int(r)
            fb[o + 1] = int(g)
            fb[o + 2] = int(b)
            p += 1
            o += 3
    return hdr


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    n = ctx.n
    fb = ctx.fb

    diag_ref = math.sqrt(11.0 * 11.0 + 16.0 * 16.0)
    scale = math.sqrt(cols * cols + rows * rows) / diag_ref
    cx = (cols - 1) * 0.5
    cy = (rows - 1) * 0.5

    dx_cols = tuple(x - cx for x in range(cols))
    dy_rows = tuple(y - cy for y in range(rows))
    corners = (
        (-cx, -cy),
        (cols - 1 - cx, -cy),
        (-cx, rows - 1 - cy),
        (cols - 1 - cx, rows - 1 - cy),
    )

    stripe_w_base = 2.0 * scale
    flare_len = 1.8 * scale
    inv_flare_len = 1.0 / flare_len
    flare_lead = 0.4 * scale
    s_margin = 3.5 * scale
    w_edge_pad = 0.5 * scale
    dur_scale = 1.0 + 0.25 * (scale - 1.0)
    sweep_min_s = 0.20 * dur_scale
    sweep_max_s = 0.35 * dur_scale

    cr = array("f", [0.0] * n)
    cg = array("f", [0.0] * n)
    cb = array("f", [0.0] * n)

    ctx.out.clear()

    def _spawn(pal_opt, dir_opt):
        dx, dy = _pick_dir(dir_opt)
        inv_l = 1.0 / math.sqrt(dx * dx + dy * dy)
        ux = dx * inv_l
        uy = dy * inv_l

        w_min = 1e9
        w_max = -1e9
        s_min = 1e9
        s_max = -1e9
        for px, py in corners:
            wv = -px * uy + py * ux
            sv = px * ux + py * uy
            if wv < w_min:
                w_min = wv
            if wv > w_max:
                w_max = wv
            if sv < s_min:
                s_min = sv
            if sv > s_max:
                s_max = sv

        w0 = random.uniform(w_min + w_edge_pad, w_max - w_edge_pad)
        w_half = (stripe_w_base * 1.5) / (abs(ux) + abs(uy))
        stripe_w = w_half / 3.0
        s_start = s_min - s_margin
        s_end = s_max + s_margin

        c1, c2, c3 = _pick_palette(pal_opt)
        dur = random.uniform(sweep_min_s, sweep_max_s)
        wx_cols = tuple(-dc * uy - w0 for dc in dx_cols)
        sx_cols = tuple(dc * ux for dc in dx_cols)
        return (
            ux, uy, wx_cols, sx_cols, w_half, stripe_w, s_start, s_end - s_start, dur,
            c1[0], c1[1], c1[2], c2[0], c2[1], c2[2], c3[0], c3[1], c3[2],
        )

    pal0 = ctx.param("palette", "auto")
    dir0 = ctx.param("direction", "all")

    # Pre-warm 3 layered stripes so frame 0 / thumbnail is immediately vibrant
    for _ in range(3):
        st = _spawn(pal0, dir0)
        steps = 8
        for i in range(steps + 1):
            sh = st[6] + st[7] * (i / steps)
            _step_sweep(
                cr, cg, cb, fb, cols, rows, dy_rows, st[2], st[3],
                st[0], st[1], st[4], st[5], sh, sh + flare_lead,
                False, flare_len, inv_flare_len, 0.965,
                st[9], st[10], st[11], st[12], st[13], st[14], st[15], st[16], st[17],
            )

    st = _spawn(pal0, dir0)
    phase_t = st[8] * 0.35
    pausing = False
    last_ms = ctx.now_ms()

    while True:
        now = ctx.now_ms()
        dt_ms = now - last_ms
        last_ms = now
        if dt_ms <= 0:
            dt_ms = FRAME_MS
        elif dt_ms > 80:
            dt_ms = 80

        pal_opt = ctx.param("palette", "auto")
        dir_opt = ctx.param("direction", "all")
        flare_on = bool(ctx.param("flare", True))
        speed = float(ctx.param("speed", 1.0))
        if speed < 0.25:
            speed = 0.25
        elif speed > 3.0:
            speed = 3.0

        dt_sim = (dt_ms / 1000.0) * speed
        decay = 0.965 ** (dt_sim * 40.0)
        phase_t += dt_sim

        if not pausing:
            dur = st[8]
            frac = phase_t / dur
            if frac >= 1.0:
                frac = 1.0
                do_flare = False
                pausing = True
                phase_t = 0.0
            else:
                do_flare = flare_on
            sh = st[6] + st[7] * frac
            ctx.out.hdr = _step_sweep(
                cr, cg, cb, fb, cols, rows, dy_rows, st[2], st[3],
                st[0], st[1], st[4], st[5], sh, sh + flare_lead,
                do_flare, flare_len, inv_flare_len, decay,
                st[9], st[10], st[11], st[12], st[13], st[14], st[15], st[16], st[17],
            )
        else:
            _step_fade(cr, cg, cb, fb, n, decay)
            ctx.out.hdr = None
            if phase_t >= _PAUSE_S:
                st = _spawn(pal_opt, dir_opt)
                pausing = False
                phase_t = 0.0

        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
