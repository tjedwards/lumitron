"""demo_aurora.py -- Aurora Borealis (coordinator scene, optional PC audio on UDP 5010).

Two overlapping, slowly folding curtains of northern light over a pitch-black fjord ridge and a dim water
reflection, under a few slow-twinkling stars. Each curtain is one shared 1-D picture: per column a fractional
lower edge ("base", a sum of two slow travelling sines, so the edge folds left and right), a height and a gain;
the pixels of that column are then shaded through a prebuilt colour table indexed by the height above the base
(bright saturated base, fading upward through the palette's mid and tip colours into black). All wave maths is
per column from a 256-entry integer sine table; the pixel loops are plain table lookups (no per-pixel trig,
no tuple allocation). The clock-overlay corner (top right) stays dark.

Standalone the scene is a slow "solar wind" of dual sines (brightness, height, fold amplitude, curtain
gaps, drifting rays), beautiful for hours, with three rare surprises: a corona substorm every ~3-5 min
(curtains surge and rise, their tips shift crimson / violet, HDR glints), a shooting star every ~60-120 s
(a short diagonal HDR streak in the upper sky) and a horizon ripple every ~90 s (a fast wave across the base).

With the PC companion's audio stream (lumitron_audiolink, UDP 5010, option pc_link) the same picture is
played by the music: bass (b0-b1) surges curtain brightness and height, mids (b2-b5) speed up and deepen the
folds, highs (b6-b7) throw glints along the bright lower edge, onsets (flux) launch a bright HDR crest that
climbs the ribbons, and each column's intensity is gently modulated by the band at its x position (a 'living
spectrum', smoothed with attack / decay EMAs and drifting, never bars). A sustained loud passage can trigger a
corona substorm. All live values enter as boosts on top of the standalone picture and are blended in / out
with an EMA: a silent stream looks exactly like standalone, 3 s without a packet blends smoothly back, and
there are no error indicators.

Params (ctx.params / scene options): palette (nordic solar_storm arctic emerald_gold cycle), pc_link (True),
reactivity (0.3..2.0, 1.0), activity (calm normal storm), reflection (True), stars (True), speed (0.1..2.5),
port (5010).
"""

import gc
import math
import random

import lumitron_run
import lumitron_audiolink

TITLE = "AURORA"
BRIGHTNESS = 0.30
FRAME_MS = 33

UDP_PORT = 5010
LIVE_TIMEOUT_MS = 3000

PROF_FLOOR = 0.2
PROF_K = 3.2
NQ = 48               # colour table steps over the curtain profile
U_LO = 0.065           # the profile starts this far (in curtain heights) below the base (the lower edge)
MQ = 16               # palette crossfade steps
SQ = 16               # substorm tip-shift steps
CYCLE_S = 60.0
FADE_S = 4.0
MAX_PULSES = 3
MAX_GLINTS = 6
FLUX_ON = 70          # onset threshold (host flux 0..255)
LOUD_ON = 0.7         # sustained loudness (level / 255, 6 s EMA) that can start a substorm
SUB_LEN = 34.0        # substorm length in model seconds
SUB_MIN_S = 170.0
SUB_MAX_S = 290.0
STAR_MIN_S = 55.0
STAR_MAX_S = 115.0
RIPPLE_MIN_S = 70.0
RIPPLE_MAX_S = 115.0

PULSE_HDR = 115       # crest peak, linear PWM (the standard peak is ~0.3 x 255)
GLINT_HDR = 110
SUB_GLINT_HDR = 120
STAR_HDR = 150

# Palette: (curtain A stops, curtain B stops, storm tip colour). Stops are (u, r, g, b); u runs 0 (base) .. 1 (tip),
# colours are the peak sRGB bytes of the ramp (<= 204: a gain of 1.25 reaches 255).
PALETTES = {
    "nordic": (
        ((0.0, 38, 204, 108), (0.2, 28, 196, 126), (0.42, 22, 150, 164), (0.64, 66, 84, 196), (0.84, 120, 56, 176),
         (1.0, 112, 40, 140)),
        ((0.0, 40, 190, 176), (0.3, 56, 140, 200), (0.6, 130, 72, 204), (0.85, 190, 56, 170), (1.0, 170, 44, 120)),
        (196, 34, 96),
    ),
    "solar_storm": (
        ((0.0, 52, 204, 66), (0.2, 96, 190, 92), (0.42, 190, 72, 172), (0.7, 202, 32, 112), (1.0, 172, 22, 56)),
        ((0.0, 84, 200, 62), (0.34, 200, 62, 160), (0.7, 192, 32, 74), (1.0, 144, 22, 44)),
        (204, 20, 60),
    ),
    "arctic": (
        ((0.0, 66, 204, 204), (0.3, 50, 160, 204), (0.6, 62, 92, 200), (0.86, 94, 62, 182), (1.0, 76, 44, 144)),
        ((0.0, 112, 204, 200), (0.34, 84, 150, 204), (0.66, 106, 92, 200), (1.0, 100, 52, 160)),
        (172, 52, 172),
    ),
    "emerald_gold": (
        ((0.0, 38, 204, 110), (0.12, 130, 204, 80), (0.28, 204, 192, 72), (0.55, 204, 110, 96), (1.0, 150, 60, 130)),
        ((0.0, 92, 204, 90), (0.2, 190, 204, 76), (0.45, 204, 140, 88), (0.8, 190, 76, 120), (1.0, 140, 56, 130)),
        (204, 62, 84),
    ),
}
CYCLE = ("nordic", "solar_storm", "arctic", "emerald_gold")
PALETTE_NAMES = CYCLE + ("cycle",)

ACTIVITY = {"calm": (0.78, 1.7, 0.7), "normal": (1.0, 1.0, 1.0), "storm": (1.18, 0.55, 1.25)}  # amplitude, event interval, substorm

STAR_RGB = (196, 212, 255)
GL_ENV = (0.55, 1.0, 0.45)      # a glint's brightness over its three frames

# curtain constants: base row (of 31), fold amplitude, height, fold cycles across the width x2, fold speeds
# (cycles/s) x2, gap-envelope cycles x2 and speeds, ray cycles x2 and speeds, gain
CUR = (
    (8.4, 3.6, 19.5, (1.55, 3.1), (0.026, -0.043), (1.9, 3.6), (0.013, -0.019), (3.4, 6.1), (0.06, -0.09), 1.0),
    (10.2, 3.0, 16.0, (1.05, 2.7), (-0.020, 0.037), (2.3, 4.2), (-0.016, 0.022), (3.9, 7.0), (-0.07, 0.1), 0.84),
)

SAT = bytes([min(255, i) for i in range(768)])   # saturating add: SAT[a + b]
SIN = [int(1024.0 * math.sin(2.0 * math.pi * i / 256.0)) for i in range(258)]


# ----------------------------------------------------------------------------------------------------------
# helpers

def _num(v, default, lo, hi):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    if v != v:
        return default
    return lo if v < lo else (hi if v > hi else v)


def _mix(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def _smooth(x):
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    return x * x * (3.0 - 2.0 * x)


def _u8(v):
    return 0 if v <= 0.0 else (255 if v >= 255.0 else int(v + 0.5))


def _sin(c):
    """sin(2 pi c) for c in cycles, from the 256-entry integer table with linear interpolation (-1..1)."""
    f = (c - math.floor(c)) * 256.0
    i = int(f)
    a = SIN[i]
    return (a + (SIN[i + 1] - a) * (f - i)) * 0.0009765625


def _ramp(stops, u):
    if u <= stops[0][0]:
        s = stops[0]
        return (s[1], s[2], s[3])
    for i in range(1, len(stops)):
        b = stops[i]
        if u <= b[0]:
            a = stops[i - 1]
            t = (u - a[0]) / (b[0] - a[0])
            return (a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t, a[3] + (b[3] - a[3]) * t)
    s = stops[-1]
    return (s[1], s[2], s[3])


def _profile(u):
    """Brightness 0..1 along a curtain: a soft sharp lower edge, a bright base, a long glowing fade, black tips."""
    if u < 0.0:
        e = (u + U_LO) / U_LO
        e = _smooth(e)
        return e * e * 0.97
    p = PROF_FLOOR + (1.0 - PROF_FLOOR) * math.exp(-PROF_K * u)
    return p * (1.0 - _smooth((u - 0.7) / 0.3))


def _tables(a, b, mq, sq):
    """The two curtains' colour tables for palette a (crossfading to b by mq / MQ) with the storm tips at sq / SQ:
    (NQ + 3) x RGB bytes indexed by the height above the base."""
    out = []
    t = mq / float(MQ)
    k = sq / float(SQ)
    for ci in (0, 1):
        tab = bytearray((NQ + 3) * 3)
        sa = PALETTES[a][ci]
        sb = PALETTES[b][ci]
        storm = _mix(PALETTES[a][2], PALETTES[b][2], t) if mq else PALETTES[a][2]
        o = 0
        for q in range(NQ + 1):
            u = q * (1.0 + U_LO) / NQ - U_LO
            uc = 0.0 if u < 0.0 else u
            c = _ramp(sa, uc)
            if mq:
                c = _mix(c, _ramp(sb, uc), t)
            if sq:
                c = _mix(c, storm, k * _smooth((uc - 0.12) / 0.55))
            p = _profile(u)
            tab[o] = _u8(c[0] * p)
            tab[o + 1] = _u8(c[1] * p)
            tab[o + 2] = _u8(c[2] * p)
            o += 3
        out.append(tab)
    return out


def _draw_set(fb, tab, cols, base, hc, gain, lo_y, hi_y):
    """Curtain pixels (replace): every column's rows from the lower edge up, table lookups only."""
    step = cols * 3
    kq = NQ / (1.0 + U_LO)
    for x in range(cols):
        g = gain[x]
        if g < 6:
            continue
        h = hc[x]
        b = base[x]
        v = b - U_LO * h
        ys = int(v)
        if ys < v:
            ys += 1
        if ys < lo_y[x]:
            ys = lo_y[x]
        ye = int(b + 0.94 * h)
        if ye > hi_y[x]:
            ye = hi_y[x]
        if ye < ys:
            continue
        inv = kq / h
        j = int(((ys - b) * inv + kq * U_LO) * 65536.0)   # table index in 16.16 fixed point
        if j < 0:
            j = 0
        dj = int(inv * 65536.0)
        o = (ys * cols + x) * 3
        for _ in range(ye - ys + 1):
            i = (j >> 16) * 3
            fb[o] = (tab[i] * g) >> 8
            fb[o + 1] = (tab[i + 1] * g) >> 8
            fb[o + 2] = (tab[i + 2] * g) >> 8
            j += dj
            o += step


def _draw_add(fb, tab, sat, cols, base, hc, gain, lo_y, hi_y):
    """Same, adding onto what is there (saturating at 255 through the `sat` table)."""
    step = cols * 3
    kq = NQ / (1.0 + U_LO)
    for x in range(cols):
        g = gain[x]
        if g < 6:
            continue
        h = hc[x]
        b = base[x]
        v = b - U_LO * h
        ys = int(v)
        if ys < v:
            ys += 1
        if ys < lo_y[x]:
            ys = lo_y[x]
        ye = int(b + 0.94 * h)
        if ye > hi_y[x]:
            ye = hi_y[x]
        if ye < ys:
            continue
        inv = kq / h
        j = int(((ys - b) * inv + kq * U_LO) * 65536.0)
        if j < 0:
            j = 0
        dj = int(inv * 65536.0)
        o = (ys * cols + x) * 3
        for _ in range(ye - ys + 1):
            i = (j >> 16) * 3
            fb[o] = sat[fb[o] + ((tab[i] * g) >> 8)]
            fb[o + 1] = sat[fb[o + 1] + ((tab[i + 1] * g) >> 8)]
            fb[o + 2] = sat[fb[o + 2] + ((tab[i + 2] * g) >> 8)]
            j += dj
            o += step


class _Geo:
    """Static composition for one panel size: water, fjord ridge, clock corner, star field."""

    def __init__(self, cols, rows, rnd):
        self.cols = cols
        self.rows = rows
        self.sc = rows / 31.0
        self.nr = 2 if rows >= 24 else 1                       # water (reflection) rows
        self.cw = 4 if cols > 16 else 2                        # the clock overlay corner (top right), kept dark
        rmax = max(1, int(3.0 * rows / 31.0 + 0.5))            # ridge rows
        ph1 = rnd.random()
        ph2 = rnd.random()
        hts = []
        for x in range(cols):
            v = 0.5 + 0.34 * _sin(1.9 * x / cols + ph1) + 0.26 * _sin(4.3 * x / cols + ph2) + rnd.uniform(-0.2, 0.2)
            h = 1 + int(v * rmax + 0.35)
            hts.append(1 if h < 1 else (rmax if h > rmax else h))
        for _ in range(2):                                     # no cliffs: neighbours differ by at most one row
            for x in range(1, cols):
                if hts[x] - hts[x - 1] > 1:
                    hts[x] = hts[x - 1] + 1
            for x in range(cols - 2, -1, -1):
                if hts[x] - hts[x + 1] > 1:
                    hts[x] = hts[x + 1] + 1
        self.ridge = hts                                       # ridge height (rows) per column
        self.lo_y = [self.nr + h for h in hts]                 # first row above the ridge
        self.hi_y = [rows - 3] * cols
        for x in range(cols - self.cw, cols):
            self.hi_y[x] = rows - self.cw - 1
        # reflection of the ridge: the water below a tall peak is darker
        self.rdark = [1.0 - 0.3 * (h - 1) for h in hts]
        n = max(3, cols * rows // 95)
        y0 = int(rows * 0.52)
        mind = 3 if cols > 16 else 2
        stars = []
        for _ in range(400):
            if len(stars) >= n:
                break
            x = rnd.randrange(cols)
            y = rnd.randrange(y0, rows)
            if x >= cols - self.cw - 1 and y >= rows - self.cw - 1:
                continue
            if any(abs(x - s[0]) < mind and abs(y - s[1]) < mind for s in stars):
                continue
            stars.append([x, y, rnd.random(), 0.28 + 0.5 * rnd.random(), 0.6 + 0.4 * rnd.random()])
        self.stars = stars


# ----------------------------------------------------------------------------------------------------------
async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb
    exp = math.exp
    rand = random.random
    uniform = random.uniform
    ticks_diff = lumitron_run.ticks_diff

    ctx.out.hue_guard = True
    ctx.out.clear()

    rcv = lumitron_audiolink.AudioReceiver(ctx.param("port", UDP_PORT))
    try:
        gc.collect()
        geo = _Geo(cols, rows, random)
        sc = geo.sc
        nr = geo.nr
        hsmall = 1.0 if rows >= 24 else 1.22      # a 16-row panel needs relatively taller curtains
        cw = geo.cw
        zeros = bytes(cols * rows * 3)
        ncur = 2
        base = [[0.0] * cols for _ in range(ncur)]
        hc = [[1.0] * cols for _ in range(ncur)]
        gain = [[0] * cols for _ in range(ncur)]
        sm = [[0.0] * cols for _ in range(ncur)]      # per-column living-spectrum EMAs
        bands = [0.0] * 8                              # smoothed band energies 0..1
        bt = [0.0] * 8                                 # their targets (the last packet)
        refl = [(0, 0, 0)] * cols
        # phases in cycles: per curtain 2 fold, 2 gap envelope, 2 ray, 1 height
        ph = [[rand() for _ in range(8)] for _ in range(ncur)]
        colsin = []         # static per-column sin / cos of each curtain's spatial frequencies
        for cur in CUR:
            ks = (cur[3][0], cur[3][1], cur[5][0], cur[5][1], cur[7][0], cur[7][1], cur[7][1] * 1.3)
            colsin.append(([[math.sin(6.283185307179586 * k * x / cols) for x in range(cols)] for k in ks],
                           [[math.cos(6.283185307179586 * k * x / cols) for x in range(cols)] for k in ks]))
        # water ripple: sin(a + c) with static c per (row, x)
        wr = [[(math.sin(6.283185307179586 * (0.19 * x + row * 0.31)), math.cos(6.283185307179586 * (0.19 * x + row * 0.31)),
                math.sin(6.283185307179586 * (0.37 * x + row * 0.5)), math.cos(6.283185307179586 * (0.37 * x + row * 0.5)))
               for x in range(cols)] for row in range(nr)]
        glints = []         # [pixel, frame, r, g, b, peak]
        pulses = []         # [age_s, strength, x_centre, half_width]
        ripples = []        # [age_s]
        shooters = []       # [x, y, vx, vy, age, life]
        st = {
            "t": 0.0, "sub_age": None, "sub_k": 1.0, "subs": 0, "sub_env": 0.0,
            "next_sub": uniform(SUB_MIN_S * 0.8, SUB_MAX_S), "next_star": uniform(STAR_MIN_S * 0.4, STAR_MAX_S),
            "next_ripple": uniform(RIPPLE_MIN_S * 0.4, RIPPLE_MAX_S), "stars": 0, "ripples": 0,
            "launched": 0, "glints_made": 0, "last_onset": -9.0, "flux_avg": 40.0, "loud": 0.0, "sub_music": 0,
            "sub_cool": 0.0, "geo": geo, "live": False,
        }
        ctx.aurora = lambda: (pulses, glints, st)    # introspection for tools/check_runtime.py

        pal_key = None
        tabs = None
        cyc = [0, 0.0]
        lk = 0.0               # live blend 0..1
        level = 0.0
        flux_hold = 0.0
        pk_q = int((0.07 + U_LO) * NQ / (1.0 + U_LO)) * 3   # table index of the bright base
        last_ms = ctx.now_ms()
        frame = 0

        while True:
            now = ctx.now_ms()
            dt_ms = ticks_diff(now, last_ms)
            if dt_ms <= 0:
                dt_ms = FRAME_MS
            elif dt_ms > 200:
                dt_ms = 200
            last_ms = now
            frame += 1
            dt = dt_ms * 0.001

            # live options (malformed values fall back to the defaults)
            pal = ctx.param("palette", "nordic")
            if pal not in PALETTE_NAMES:
                pal = "nordic"
            link = ctx.param("pc_link", True) not in (False, 0, "0", "false")
            react = _num(ctx.param("reactivity", 1.0), 1.0, 0.3, 2.0)
            act = ctx.param("activity", "normal")
            amp_k, ev_k, sub_k = ACTIVITY.get(act, ACTIVITY["normal"]) if isinstance(act, str) else ACTIVITY["normal"]
            want_refl = ctx.param("reflection", True) not in (False, 0, "0", "false")
            want_stars = ctx.param("stars", True) not in (False, 0, "0", "false")
            spd = _num(ctx.param("speed", 1.0), 1.0, 0.1, 2.5)
            sdt = dt * spd
            if sdt > 0.1:
                sdt = 0.1

            # ---- the PC's audio stream (drained every frame; ignored with pc_link off)
            s = rcv.poll(now)
            live = bool(link and rcv.is_live(now))
            onset = 0.0
            if s is not None and link:
                level = s[0] / 255.0
                for i in range(8):
                    v = (s[2][i] / 255.0 - 0.1) * 1.11
                    bt[i] = 0.0 if v < 0.0 else v
                if s[1] > flux_hold:
                    flux_hold = s[1]
            if not live:
                flux_hold = 0.0      # (the held bands fade out with the live blend, no snap)
            if live:
                lk += (1.0 - lk) * (1.0 - exp(-dt / 0.6))
            else:
                lk += (0.0 - lk) * (1.0 - exp(-dt / 1.6))
                if lk < 0.002:
                    lk = 0.0
            for i in range(8):
                tg = bt[i]
                c = bands[i]
                bands[i] = c + (tg - c) * (1.0 - exp(-dt / (0.07 if tg > c else 0.4)))
            bass = (bands[0] + bands[1]) * 0.5 * lk * react
            mids = (bands[2] + bands[3] + bands[4] + bands[5]) * 0.25 * lk * react
            highs = (bands[6] + bands[7]) * 0.5 * lk * react
            lvl = level * lk * react
            st["live"] = live
            mean_b = sum(bands) * 0.125

            # onsets launch a crest that climbs the ribbons
            t = st["t"] = st["t"] + sdt
            fx = flux_hold
            flux_hold = 0.0
            if live and fx > 0:
                thr = st["flux_avg"] * 1.5
                if thr < FLUX_ON:
                    thr = FLUX_ON
                if fx >= thr and t - st["last_onset"] > 0.16 and lk > 0.3 and len(pulses) < MAX_PULSES:
                    onset = 0.35 + (fx - thr) / 160.0
                    if onset > 1.0:
                        onset = 1.0
                    pulses.append([0.0, onset * (0.6 + 0.4 * min(react, 1.5)), uniform(0.0, cols - 1.0),
                                   cols * uniform(0.5, 0.8)])
                    st["last_onset"] = t
                    st["launched"] += 1
                st["flux_avg"] += (fx - st["flux_avg"]) * 0.05

            # ---- surprises (timers run in model time)
            loud = st["loud"]
            loud += (level * lk - loud) * (1.0 - exp(-dt / 6.0))
            st["loud"] = loud
            if st["sub_cool"] > 0.0:
                st["sub_cool"] -= sdt
            sa = st["sub_age"]
            if sa is None:
                st["next_sub"] -= sdt
                if st["next_sub"] <= 0.0:
                    st["sub_age"] = sa = 0.0
                    st["sub_k"] = sub_k
                    st["subs"] += 1
                    st["next_sub"] = uniform(SUB_MIN_S, SUB_MAX_S) * ev_k
                    st["sub_cool"] = 70.0
                elif loud > LOUD_ON and st["sub_cool"] <= 0.0 and lk > 0.9 and link:
                    st["sub_age"] = sa = 0.0
                    st["sub_k"] = 0.85 * sub_k
                    st["subs"] += 1
                    st["sub_music"] += 1
                    st["next_sub"] = max(st["next_sub"], 90.0)
                    st["sub_cool"] = 90.0
            sub = 0.0
            if sa is not None:
                sa += sdt
                if sa >= SUB_LEN:
                    st["sub_age"] = None
                else:
                    st["sub_age"] = sa
                    if sa < 4.0:
                        sub = _smooth(sa / 4.0)
                    elif sa < 15.0:
                        sub = 1.0
                    else:
                        sub = 1.0 - _smooth((sa - 15.0) / (SUB_LEN - 15.0))
                    sub *= st["sub_k"]
            st["sub_env"] = sub
            st["next_star"] -= sdt
            if st["next_star"] <= 0.0:
                st["next_star"] = uniform(STAR_MIN_S, STAR_MAX_S) * ev_k
                if want_stars and len(shooters) < 1:
                    d = 1.0 if rand() < 0.5 else -1.0
                    x0 = uniform(cols * 0.25, cols * 0.55) if d > 0 else uniform(cols * 0.45, cols * 0.75)
                    shooters.append([x0, rows - uniform(2.0, 5.0) * sc - 1.0, d * uniform(8.0, 12.0) * cols / 21.0,
                                     -uniform(4.0, 6.5) * sc, 0.0, uniform(0.55, 0.8)])
                    st["stars"] += 1
            st["next_ripple"] -= sdt
            if st["next_ripple"] <= 0.0:
                st["next_ripple"] = uniform(RIPPLE_MIN_S, RIPPLE_MAX_S) * ev_k
                if len(ripples) < 1:
                    ripples.append([0.0])
                    st["ripples"] += 1

            # ---- the standalone "solar wind" (slow dual sines) and the live boosts on top of it
            gS = 0.9 + 0.1 * _sin(t * 0.0061 + 0.3) + 0.06 * _sin(t * 0.0173 + 1.1)
            hS = 1.0 + 0.1 * _sin(t * 0.0047 + 0.7) + 0.06 * _sin(t * 0.0131 + 2.3)
            ab = 1.0 + 0.5 * mids + 0.5 * sub        # fold amplitude
            fs = 1.0 + 1.1 * mids + 1.5 * sub        # fold speed
            g_all = gS * amp_k * (1.0 + 0.24 * bass + 0.06 * lvl + 0.3 * sub)
            h_all = hS * (1.0 + 0.24 * bass + 0.26 * sub)
            ray_a = 0.2 + 0.10 * sub + 0.05 * mids
            spec_k = 0.5 * react * lk
            a_up = 1.0 - exp(-dt / 0.1)
            a_dn = 1.0 - exp(-dt / 0.5)

            # palette tables (rebuilt only when the crossfade / substorm tip shift quantises to a new step)
            if pal == "cycle":
                cyc[1] += sdt
                if cyc[1] >= CYCLE_S:
                    cyc[1] = 0.0
                    cyc[0] = (cyc[0] + 1) % len(CYCLE)
                a_n = CYCLE[cyc[0]]
                b_n = CYCLE[(cyc[0] + 1) % len(CYCLE)]
                m = (cyc[1] - (CYCLE_S - FADE_S)) / FADE_S
                mq = 0 if m <= 0.0 else min(MQ, int(m * MQ + 0.5))
            else:
                a_n = b_n = pal
                mq = 0
            sq = int((sub if sub < 1.0 else 1.0) * SQ + 0.5)
            key = (a_n, b_n, mq, sq)
            if key != pal_key:
                pal_key = key
                tabs = _tables(a_n, b_n, mq, sq)

            # ---- per-column curtain parameters
            rip = ripples[0][0] / 2.6 if ripples else -1.0
            for ci in range(ncur):
                (yb, fa, hh, fk, fv, ek, ev, rk, rv, cg) = CUR[ci]
                p = ph[ci]
                p[0] += sdt * fv[0] * fs
                p[1] += sdt * fv[1] * fs
                p[2] += sdt * ev[0]
                p[3] += sdt * ev[1]
                p[4] += sdt * rv[0] * (1.0 + 0.8 * mids)
                p[5] += sdt * rv[1] * (1.0 + 0.8 * mids)
                p[6] += sdt * rv[1] * 1.7
                p[7] += sdt * 0.017
                # sin(p + k x) = sin p cos(kx) + cos p sin(kx): the static column tables times 2 table lookups
                sp = [_sin(p[j]) for j in range(7)]
                cp = [_sin(p[j] + 0.25) for j in range(7)]
                ts, tc = colsin[ci]
                s0, s1, s2, s3, s4, s5, s6 = ts
                c0, c1, c2, c3, c4, c5, c6 = tc
                sp0, sp1, sp2, sp3, sp4, sp5, sp6 = sp
                cp0, cp1, cp2, cp3, cp4, cp5, cp6 = cp
                bs = base[ci]
                hs = hc[ci]
                gn = gain[ci]
                sc_ = sm[ci]
                amp = fa * sc * ab * amp_k
                yb_ = yb * sc
                hh_ = hh * sc * h_all * hsmall
                gg_ = cg * g_all
                drift = 1.6 * _sin(p[7] + ci * 0.37) * (1.0 if ci == 0 else -1.0)
                live_cols = lk > 0.0
                for x in range(cols):
                    b = yb_ + amp * (0.62 * (sp0 * c0[x] + cp0 * s0[x]) + 0.38 * (sp1 * c1[x] + cp1 * s1[x]))
                    # the gap envelope: the ribbon is thinner / absent in places and slides slowly
                    env = 0.6 + 0.6 * (sp2 * c2[x] + cp2 * s2[x]) + 0.34 * (sp3 * c3[x] + cp3 * s3[x])
                    env = 0.0 if env < 0.0 else (1.0 if env > 1.0 else env * env * (3.0 - 2.0 * env))
                    env = env * 0.95 + 0.05
                    ray = (1.0 - ray_a) + ray_a * (0.62 * (sp4 * c4[x] + cp4 * s4[x]) + 0.38 * (sp5 * c5[x] + cp5 * s5[x]))
                    # living spectrum: the band at this x (A left -> right, B right -> left, both drifting)
                    c = sc_[x]
                    if live_cols or c > 0.0005:
                        if live_cols:
                            pos = x * 7.0 / (cols - 1) + drift
                            if ci:
                                pos = 7.0 - pos
                            pos = 0.0 if pos < 0.0 else (7.0 if pos > 7.0 else pos)
                            i0 = int(pos)
                            if i0 > 6:
                                i0 = 6
                            sv = bands[i0] + (bands[i0 + 1] - bands[i0]) * (pos - i0) - 0.5 * mean_b
                            tg = sv if sv > 0.0 else sv * 0.5
                        else:
                            tg = 0.0
                        c += (tg - c) * (a_up if tg > c else a_dn)
                        sc_[x] = c
                    else:
                        c = 0.0
                    bs[x] = b
                    hs[x] = hh_ * (0.62 + 0.38 * env) * (0.68 + 0.4 * (0.5 + 0.5 * (sp6 * c6[x] + cp6 * s6[x]))) * (1.0 + 0.45 * c)
                    gn[x] = gg_ * env * ray * (1.0 + 0.9 * spec_k * c)
                # soften the per-column rays (1-2-1) so they read as 2-3 px wide shafts, not bars
                a_ = hs[0]
                b_ = gn[0]
                for x in range(cols - 1):
                    h_ = hs[x]
                    g_ = gn[x]
                    hs[x] = (a_ + 2.0 * h_ + hs[x + 1]) * 0.25 if x else (2.0 * h_ + hs[1]) * 0.3333
                    gn[x] = (b_ + 2.0 * g_ + gn[x + 1]) * 0.25 if x else (2.0 * g_ + gn[1]) * 0.3333
                    a_ = h_
                    b_ = g_
                # ripple across the base and the fold's steepness (a fold seen edge-on glows brighter)
                for x in range(cols):
                    sl = (bs[x + 1] if x + 1 < cols else bs[x]) - (bs[x - 1] if x > 0 else bs[x])
                    if sl < 0.0:
                        sl = -sl
                    sl *= 0.5 / (sc * 1.2)
                    if sl > 1.5:
                        sl = 1.5
                    g = gn[x] * (1.0 + 0.3 * sl)
                    if rip >= 0.0:
                        d = x - (-3.0 + rip * (cols + 6.0))
                        if d < 0.0:
                            d = -d
                        if d < 3.0:
                            w = 1.0 - d / 3.0
                            g *= 1.0 + 0.9 * w * w
                            bs[x] -= 0.7 * sc * w
                    gi = int(g * 256.0)
                    gn[x] = 300 if gi > 300 else gi
            if ripples:
                ripples[0][0] += sdt
                if ripples[0][0] >= 2.6:
                    ripples.pop()

            # ---- draw
            fb[:] = zeros
            _draw_set(fb, tabs[0], cols, base[0], hc[0], gain[0], geo.lo_y, geo.hi_y)
            _draw_add(fb, tabs[1], SAT, cols, base[1], hc[1], gain[1], geo.lo_y, geo.hi_y)
            hdr = []

            # onset crests climbing the ribbons (HDR on the crest)
            if pulses:
                keep = []
                for pu in pulses:
                    pu[0] += sdt
                    age = pu[0]
                    if age > 2.4:
                        continue
                    keep.append(pu)
                    spd_r = 10.5 * sc
                    for x in range(cols):
                        wx = 1.0 - abs(x - pu[2]) / pu[3]
                        if wx <= 0.0:
                            continue
                        wx = wx * wx * (3.0 - 2.0 * wx)
                        for ci in range(ncur):
                            b = base[ci][x]
                            h = hc[ci][x]
                            hr = age * spd_r
                            if hr > h * 0.95 or gain[ci][x] < 20:
                                continue
                            fade = 1.0 - hr / (h * 0.95)
                            yc = b + hr
                            y0 = int(yc)
                            for y in (y0, y0 + 1):
                                if y < geo.lo_y[x] or y > geo.hi_y[x]:
                                    continue
                                w = 1.0 - abs(y - yc) / 1.3
                                if w <= 0.0:
                                    continue
                                k = pu[1] * wx * fade * w
                                o = (y * cols + x) * 3
                                r_ = fb[o]
                                g_ = fb[o + 1]
                                b_ = fb[o + 2]
                                m_ = r_ if r_ > g_ else g_
                                if b_ > m_:
                                    m_ = b_
                                if m_ < 28:
                                    continue
                                f = 1.0 + 0.5 * k
                                fb[o] = _u8(r_ * f)
                                fb[o + 1] = _u8(g_ * f)
                                fb[o + 2] = _u8(b_ * f)
                                e = PULSE_HDR * k / m_
                                hdr.append((y * cols + x, int(r_ * e), int(g_ * e), int(b_ * e)))
                pulses[:] = keep

            # glints: highs sparkle along the bright lower edge; a substorm adds some on the upper curtain
            if live and highs > 0.08 and len(glints) < MAX_GLINTS:
                if rand() < 0.5 * highs ** 1.5 * 2.0:
                    ci = 0 if rand() < 0.6 else 1
                    x = int(rand() * cols)
                    y = int(base[ci][x] + 0.2 + rand() * 1.3)
                    if geo.lo_y[x] <= y <= geo.hi_y[x]:
                        o = (y * cols + x) * 3
                        m_ = max(fb[o], fb[o + 1], fb[o + 2])
                        if m_ >= 40:
                            k = 255.0 / m_
                            glints.append([y * cols + x, 0, int(fb[o] * k), int(fb[o + 1] * k), int(fb[o + 2] * k),
                                           GLINT_HDR])
                            st["glints_made"] += 1
            if sub > 0.55 and len(glints) < MAX_GLINTS and rand() < 0.22 * sub:
                ci = int(rand() * ncur)
                x = int(rand() * cols)
                y = int(base[ci][x] + hc[ci][x] * (0.25 + 0.5 * rand()))
                if geo.lo_y[x] <= y <= geo.hi_y[x]:
                    o = (y * cols + x) * 3
                    m_ = max(fb[o], fb[o + 1], fb[o + 2])
                    if m_ >= 36:
                        k = 255.0 / m_
                        glints.append([y * cols + x, 0, int(fb[o] * k), int(fb[o + 1] * k), int(fb[o + 2] * k),
                                       SUB_GLINT_HDR])
                        st["glints_made"] += 1
            if glints:
                keep = []
                for gl in glints:
                    f = GL_ENV[gl[1]]
                    o = gl[0] * 3
                    pk = gl[5] * f
                    hdr.append((gl[0], int(gl[2] * pk / 255.0), int(gl[3] * pk / 255.0), int(gl[4] * pk / 255.0)))
                    k = int(70 * f)
                    for c in range(3):
                        v = fb[o + c]
                        fb[o + c] = v + (((255 - v) * k) >> 8)
                    gl[1] += 1
                    if gl[1] < len(GL_ENV):
                        keep.append(gl)
                glints[:] = keep

            # stars: dim, slow twinkle, only where the sky is dark (a curtain fades them out)
            if want_stars:
                for sx, sy, sp, sr, spk in geo.stars:
                    o = (sy * cols + sx) * 3
                    m_ = max(fb[o], fb[o + 1], fb[o + 2])
                    if m_ >= 90:
                        continue
                    tw = 0.5 + 0.5 * _sin(sp + t * sr * 0.16)
                    tw = 0.3 + 0.7 * tw * tw
                    k = spk * tw * (1.0 - m_ / 90.0) * 96.0
                    fb[o] = _u8(fb[o] + STAR_RGB[0] * k / 255.0)
                    fb[o + 1] = _u8(fb[o + 1] + STAR_RGB[1] * k / 255.0)
                    fb[o + 2] = _u8(fb[o + 2] + STAR_RGB[2] * k / 255.0)

            # shooting star: a short diagonal HDR streak in the upper sky
            if shooters:
                keep = []
                for sh in shooters:
                    sh[4] += sdt
                    if sh[4] >= sh[5]:
                        continue
                    keep.append(sh)
                    fade = 1.0 - sh[4] / sh[5]
                    for i in range(4):
                        px = sh[0] + sh[2] * sh[4] - sh[2] * i * 0.045
                        py = sh[1] + sh[3] * sh[4] - sh[3] * i * 0.045
                        xi = int(px + 0.5)
                        yi = int(py + 0.5)
                        if xi < 0 or xi >= cols or yi < 0 or yi >= rows:
                            continue
                        if xi >= cols - cw - 1 and yi >= rows - cw - 1:
                            continue
                        e = (1.0, 0.5, 0.25, 0.1)[i] * fade
                        o = (yi * cols + xi) * 3
                        fb[o] = max(fb[o], _u8(120 * e))
                        fb[o + 1] = max(fb[o + 1], _u8(130 * e))
                        fb[o + 2] = max(fb[o + 2], _u8(160 * e))
                        hdr.append((yi * cols + xi, int(STAR_HDR * e * 0.8), int(STAR_HDR * e * 0.88), int(STAR_HDR * e)))
                shooters[:] = keep

            # water reflection: the curtains' bright base mirrored at ~25 %, darker under the ridge, rippling
            if want_refl:
                tr = t * 1.3
                wa = _sin(tr * 0.13)
                wb = _sin(tr * 0.13 + 0.25)
                wc = _sin(-tr * 0.21)
                wd = _sin(-tr * 0.21 + 0.25)
                for x in range(cols):
                    r_ = g_ = b_ = 0
                    for ci in range(ncur):
                        gg = gain[ci][x]
                        tb = tabs[ci]
                        r_ += (tb[pk_q] * gg) >> 8
                        g_ += (tb[pk_q + 1] * gg) >> 8
                        b_ += (tb[pk_q + 2] * gg) >> 8
                    d = geo.rdark[x]
                    for k in range(nr):
                        row = nr - 1 - k           # row nr-1 is next to the shore
                        s1, c1, s2, c2 = wr[row][x]
                        f = 0.32 * d * (0.78 + 0.22 * (wa * c1 + wb * s1) + 0.12 * (wc * c2 + wd * s2)) * (0.62 if k else 1.0)
                        o = (row * cols + x) * 3
                        v = int(r_ * f)
                        fb[o] = 255 if v > 255 else v
                        v = int(g_ * f)
                        fb[o + 1] = 255 if v > 255 else v
                        v = int(b_ * f)
                        fb[o + 2] = 255 if v > 255 else v

            ctx.out.hdr = hdr
            if frame % 30 == 1:
                ctx.status("aurora %s lvl %.2f bass %.2f sub %.2f pulses %d glints %d" % (
                    "live" if live else "solo", level * lk, bass, sub, len(pulses), len(glints)))
            await ctx.present()
    finally:
        rcv.close()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
