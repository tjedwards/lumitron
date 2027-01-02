"""demo_lava.py -- Lava Lamp (coordinator scene, optional PC telemetry on UDP 5009).

A brushed-metal base, a glass bottle full of translucent liquid and a heater coil on the glass floor that
glows (HDR) with the lamp's heat. Wax metaballs (two anchored, wobbling pool blobs plus 4-7 free buoyant
blobs) warm near the coil, rise, stretch, pinch off from the molten pool, cool at the top and sink again.
Exterior pixels stay black (clock-overlay corner stays clean, saves power).

Rendering: the blobs' field is summed on a half-resolution grid with integer maths (a 64-entry kernel table
indexed by squared distance, no sqrt/division in the loops), bilinearly upsampled to the vessel pixels and
mapped through a per-palette LUT (translucent liquid -> bright backlit meniscus rim -> rich wax core, one
band per height). Bubbles, glints, glass and the coil are drawn on top; no per-pixel tuple allocation.

Standalone the heater power is a slow dual-sine (0.35..0.75). With the PC companion's telemetry stream
(lumitron_telemetry, UDP 5009, option pc_link) CPU load drives the heater power (more and faster blobs; bigger
pinch-offs above ~85% sustained), CPU temperature drives the "thermal" palette (cool blue -> amber -> molten;
a slow virtual thermal model stands in when the PC has no sensor) and network rx/tx spikes release bubbles.
Live values are blended in with an EMA and blended back out after 6 s of silence; no error indicators.

Params (ctx.params / scene options): palette (classic thermal sunset ocean toxic amethyst cycle), wax_color and
liquid_color ([r, g, b] or None: override that part of any palette; the ramps are derived from the one colour), vessel
(bottle full), pc_link (True), heat (0.4..2.0, 1.0), viscosity (calm normal lively), bubbles (True),
speed (0.1..2.5), port (5009). Rare surprises (measured in simulation, see tools/check_runtime.py): a
super-blob pinch-off every ~2-3 min and a fizz train of bubbles through a blob about every 90 s.
"""

import gc
import math
import random

import lumitron_run
import lumitron_telemetry

TITLE = "LAVA LAMP"
BRIGHTNESS = 0.16
FRAME_MS = 33

UDP_PORT = 5009
LIVE_TIMEOUT_MS = 6000

NB = 8          # LUT height bands
LUT_N = 128     # LUT entries per band (field cell average / 2)
ISO = 96        # field value (0..255) of the wax surface
CYCLE_S = 45.0
FADE_S = 3.0
SUPER_MIN_S = 125.0
SUPER_MAX_S = 185.0
FIZZ_MIN_S = 70.0
FIZZ_MAX_S = 110.0
MAX_BUBBLES = 8
MAX_DROPS = 2

# Palette: (liquid low, liquid high, rim low, rim high, core low (hot, base), core high (deep, top), heater)
PALETTES = {
    "classic": ((136, 22, 58), (92, 18, 104), (255, 176, 84), (255, 140, 112),
                (255, 104, 34), (226, 44, 84), (255, 188, 104)),
    "sunset": ((140, 32, 84), (44, 30, 128), (255, 210, 132), (255, 150, 170),
               (255, 100, 92), (232, 56, 150), (255, 190, 120)),
    "ocean": ((10, 78, 112), (8, 34, 104), (150, 255, 232), (110, 220, 255),
              (28, 214, 190), (24, 130, 226), (170, 255, 228)),
    "toxic": ((24, 98, 36), (14, 56, 80), (232, 255, 112), (180, 255, 150),
              (128, 255, 40), (40, 214, 84), (224, 255, 130)),
    "amethyst": ((70, 24, 130), (30, 20, 100), (255, 176, 255), (230, 150, 255),
                 (196, 72, 255), (120, 44, 232), (250, 190, 255)),
}
THERMAL_STOPS = (
    ((14, 56, 128), (10, 30, 104), (150, 232, 255), (120, 200, 255),
     (46, 150, 255), (34, 80, 232), (170, 215, 255)),
    PALETTES["classic"],
    ((176, 46, 22), (96, 24, 52), (255, 244, 176), (255, 190, 120),
     (255, 176, 52), (255, 84, 44), (255, 214, 140)),
)
CYCLE = ("classic", "sunset", "ocean", "toxic", "amethyst", "thermal")
PALETTE_NAMES = CYCLE + ("cycle",)

METAL_LO = (34, 38, 54)
METAL_HI = (112, 120, 144)
GLASS = (150, 176, 238)
SPEC = (236, 242, 255)
BUBBLE = (255, 238, 205)

VISCOSITY = {"calm": (1.35, 0.85, 0.6), "normal": (1.0, 1.0, 1.0), "lively": (0.78, 1.2, 1.5)}  # drag, buoyancy, swirl

_KERNEL = [int(255.0 * (1.0 - i / 63.0) ** 2 + 0.5) for i in range(64)]
LIQ_K = 0.62
WAX_K = 0.66
RIM_K = 0.86      # liquid is a dim translucent backdrop (sRGB scale)
LIQ_SAT = 0.8     # ...and a little less saturated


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


def _rgb(v):
    """A picked colour [r, g, b] (0..255) -> tuple, or None when unset / malformed."""
    try:
        r, g, b = v
        return (max(0, min(255, int(r))), max(0, min(255, int(g))), max(0, min(255, int(b))))
    except (TypeError, ValueError):
        return None


def _lum(c):
    return c[0] * 0.3 + c[1] * 0.59 + c[2] * 0.11


def _norm(c, y):
    """Scale c to luminance y (a near-black pick becomes a grey first), keeping every channel <= 255."""
    l = _lum(c)
    if l < 12.0:
        k = l / 12.0
        c = _mix((46.0, 46.0, 46.0), c, k)
        l = _lum(c)
    k = y / l
    v = (c[0] * k, c[1] * k, c[2] * k)
    m = max(v)
    if m > 255.0:
        v = (v[0] * 255.0 / m, v[1] * 255.0 / m, v[2] * 255.0 / m)
    return v


def _cap(c, cap):
    """Limit the linear light (sum of gamma-2.2 channels, ~LED current) so saturated picks draw like the themes."""
    e = (c[0] / 255.0) ** 2.2 + (c[1] / 255.0) ** 2.2 + (c[2] / 255.0) ** 2.2
    if e <= cap:
        return c
    k = (cap / e) ** (1.0 / 2.2)
    return (c[0] * k, c[1] * k, c[2] * k)


def _custom(cols, wax, liq):
    """Override the wax and / or liquid of a resolved palette with ramps derived from one picked colour each."""
    liq_lo, liq_hi, rim_lo, rim_hi, core_lo, core_hi, heater = cols
    if wax is not None:
        w = (float(wax[0]), float(wax[1]), float(wax[2]))
        core_lo = _cap(_norm(_mix(w, (255.0, 150.0, 60.0), 0.22), 140.0), 0.95)
        core_hi = _cap(_norm(w, 105.0), 0.7)
        rim_lo = _cap(_norm(_mix(w, (255.0, 255.0, 255.0), 0.38), 190.0), 1.35)
        rim_hi = _cap(_norm(_mix(w, (255.0, 255.0, 255.0), 0.3), 170.0), 1.2)
        heater = _norm(_mix(w, (255.0, 205.0, 130.0), 0.55), 200.0)
    if liq is not None:
        c = (float(liq[0]), float(liq[1]), float(liq[2]))
        liq_lo = _norm(_mix(c, (255.0, 110.0, 60.0), 0.3), 62.0)
        liq_hi = _norm(c, 46.0)
    if wax is not None or liq is not None:
        # keep the wax readable against the liquid: dim the liquid until the luminance contrast is ~2.2x
        lw = min(_lum(core_hi), _lum(rim_hi)) * WAX_K
        ll = _lum(liq_lo) * LIQ_K
        lim = max(lw / 2.2, 5.0)
        if ll > lim:
            k = lim / ll
            liq_lo = (liq_lo[0] * k, liq_lo[1] * k, liq_lo[2] * k)
            liq_hi = (liq_hi[0] * k, liq_hi[1] * k, liq_hi[2] * k)
    return (liq_lo, liq_hi, rim_lo, rim_hi, core_lo, core_hi, heater)


def _resolve(name, th):
    """The 7 palette colours for a palette name (the thermal one lerps its stops by th 0..1)."""
    if name == "thermal":
        x = th * 2.0
        if x <= 1.0:
            a, b, t = THERMAL_STOPS[0], THERMAL_STOPS[1], x
        else:
            a, b, t = THERMAL_STOPS[1], THERMAL_STOPS[2], x - 1.0
        return tuple(_mix(a[i], b[i], t) for i in range(7))
    return PALETTES.get(name, PALETTES["classic"])


def _build_lut(cols7):
    """NB bands x LUT_N entries x RGB: liquid (warm halo near the wax) -> meniscus rim -> core -> hot core."""
    liq_lo, liq_hi, rim_lo, rim_hi, core_lo, core_hi, _ = cols7
    out = bytearray(NB * LUT_N * 3)
    o = 0
    for b in range(NB):
        f = b / (NB - 1.0)
        wf = 1.0 - f / 0.42
        wf = 0.0 if wf < 0.0 else wf * wf * (3.0 - 2.0 * wf)
        liq = _mix(liq_hi, liq_lo, wf)      # warm only in the bottom third
        lm = (liq[0] * 0.3 + liq[1] * 0.59 + liq[2] * 0.11)
        liq = _mix((lm, lm, lm), liq, LIQ_SAT)
        liq = (liq[0] * LIQ_K, liq[1] * LIQ_K, liq[2] * LIQ_K)
        rim = _mix(rim_lo, rim_hi, f)
        core = _mix(core_lo, core_hi, f)
        rim = (rim[0] * RIM_K, rim[1] * RIM_K, rim[2] * RIM_K)
        core = (core[0] * WAX_K, core[1] * WAX_K, core[2] * WAX_K)
        for i in range(LUT_N):
            a = i * 2.0
            g = a / (ISO - 14.0)
            if g > 1.0:
                g = 1.0
            c = liq
            k = 1.0 + 0.28 * g * g
            c = (c[0] * k, c[1] * k, c[2] * k)
            w1 = _smooth((a - (ISO - 16.0)) / 22.0)
            w2 = _smooth((a - (ISO + 10.0)) / 56.0)
            w3 = _smooth((a - 150.0) / 100.0) * 0.5
            c = _mix(c, rim, w1)
            c = _mix(c, core, w2)
            c = _mix(c, rim, w3)
            out[o] = _u8(c[0])
            out[o + 1] = _u8(c[1])
            out[o + 2] = _u8(c[2])
            o += 3
    return out


class _Geo:
    """Vessel geometry and the precomputed per-pixel tables for one panel size and vessel mode."""

    def __init__(self, cols, rows, full):
        self.cols = cols
        self.rows = rows
        self.full = full
        small = cols < 16
        self.small = small
        self.cx = (cols - 1) // 2
        hw = [-1] * rows
        base = []
        cap = []
        if full:
            y0, y1 = 0, rows - 1
            for y in range(rows):
                hw[y] = cols // 2
        else:
            if small:
                base_h, cap_h, bot, belly, neck = 2, 2, 3.0, 4.0, 3.0
                base_hw, cap_hw, belly_lo, belly_hi = (3, 3), (2, 2), 2, 5
            elif cols > rows:
                base_h, cap_h, bot, belly, neck = 2, 2, 8.5, 11.5, 8.5
                base_hw, cap_hw, belly_lo, belly_hi = (10, 9), (8, 7), 3, 6
            else:
                base_h, cap_h, bot, belly, neck = 4, 3, 6.0, 8.0, 6.0
                base_hw, cap_hw, belly_lo, belly_hi = (7, 6, 6, 5), (5, 5, 4), 3, 9
            y0 = base_h
            y1 = rows - 1 - cap_h
            top = y1 - y0
            for y in range(y0, y1 + 1):
                dy = y - y0
                if dy == 0:
                    w = bot
                elif dy < belly_lo:
                    w = bot + (belly - bot) * dy / belly_lo
                elif dy <= belly_hi:
                    w = belly
                else:
                    w = belly - (belly - neck) * (dy - belly_hi) / float(max(1, top - belly_hi))
                hw[y] = int(w + 0.5)
            for i in range(base_h):
                base.append((i, base_hw[i]))
            for i in range(cap_h):
                cap.append((y1 + 1 + i, cap_hw[i]))
        self.y0 = y0
        self.y1 = y1
        self.hw = hw
        self.H = float(y1 - y0 + 1)
        self.maxhw = max(hw)
        self.base = base
        self.cap = cap
        # wall positions (px from the centre line to the glass), one per row, interpolated by the physics
        self.wall = [h + 0.5 if h >= 0 else 0.0 for h in hw]
        self.sc = (y1 - y0 + 1) / 24.0
        self.rsc = 0.62 if small else (0.78 if cols > rows else 1.0)
        # field grid: cell (i, j) sits at pixel (xa + 2 i, y0 + 2 j)
        self.xa = self.cx - self.maxhw
        self.gw = self.maxhw + 2
        self.gh = ((y1 - y0) >> 1) + 2
        self.ncell = self.gw * self.gh
        self._tables()

    def _tables(self):
        cols = self.cols
        y0, y1, cx, xa, gw = self.y0, self.y1, self.cx, self.xa, self.gw
        px = []
        for y in range(y0, y1 + 1):
            h = self.hw[y]
            band = int((y - y0) * NB / self.H)
            if band >= NB:
                band = NB - 1
            lo = band * LUT_N * 3
            j0 = (y - y0) >> 1
            fy = (y - y0) & 1
            for x in range(cx - h, cx + h + 1):
                i0 = (x - xa) >> 1
                fx = (x - xa) & 1
                a = j0 * gw + i0
                px.append(((y * cols + x) * 3, a, a + fx, a + fy * gw, a + fy * gw + fx, lo))
        self.px = px
        # the coil row (vessel bottom) and the first wax rows above it
        self.coil = [(y0 * cols + x, (y0 * cols + x) * 3, x - cx)
                     for x in range(cx - self.hw[y0], cx + self.hw[y0] + 1)]
        self.wax_row = []
        yy = y0 + 1
        for x in range(cx - min(self.hw[yy], 6), cx + min(self.hw[yy], 6) + 1):
            j0 = (yy - y0) >> 1
            fy = (yy - y0) & 1
            i0 = (x - xa) >> 1
            fx = (x - xa) & 1
            a = j0 * gw + i0
            self.wax_row.append((yy * cols + x, a, a + fx, a + fy * gw, a + fy * gw + fx))
        # warm light on the first wax rows around the coil: (fb offset, weight 0..255)
        glow = []
        reach = 8.0 if not self.full else cols * 0.5 + 1.0
        for dy in range(1, 4):
            y = y0 + dy
            if y > y1:
                break
            for x in range(cx - self.hw[y], cx + self.hw[y] + 1):
                w = (1.0 - abs(x - cx) / reach) * (1.0 - (dy - 1) / 3.2)
                if w > 0.05:
                    glow.append(((y * cols + x) * 3, int(255 * w)))
        self.glow = glow
        # glass: left / right edge pixels and a one-pixel specular streak just inside the left edge
        self.edge_l = []
        self.edge_r = []
        self.spec = []
        if not self.full:
            ys, ye = y0 + 3, y1 - 1
            for y in range(y0 + 1, y1 + 1):
                h = self.hw[y]
                self.edge_l.append(((y * cols + cx - h) * 3))
                self.edge_r.append(((y * cols + cx + h) * 3))
                if ys <= y <= ye and h >= 3:
                    s = math.sin(math.pi * (y - ys + 0.5) / (ye - ys + 1.0))
                    self.spec.append(((y * cols + cx - h + 1) * 3, int(40 * s ** 0.6)))
        # caps: (fb offset, brushed shade 0..1, kind 0 base / 1 top, row fraction)
        self.caps = []
        for kind, rowsl in ((0, self.base), (1, self.cap)):
            n = len(rowsl)
            for r, (yy_, h) in enumerate(rowsl):
                y = r if kind == 0 else yy_
                for x in range(cx - h, cx + h + 1):
                    dx = x - cx
                    sh = 0.5 + 0.5 * math.cos(dx * 0.42) - 0.07 * (r & 1)
                    frac = (r + 1.0) / n if kind == 0 else 1.0 - r / float(max(1, n - 1)) * 0.0
                    if kind == 1:
                        frac = r / float(max(1, n - 1))
                    self.caps.append(((y * cols + x) * 3, sh, kind, frac))

    def wall_at(self, y):
        y0, y1 = self.y0, self.y1
        if y <= y0:
            return self.wall[y0]
        if y >= y1:
            return self.wall[y1]
        yi = int(y)
        f = y - yi
        w = self.wall
        return w[yi] + (w[yi + 1] - w[yi]) * f


# ----------------------------------------------------------------------------------------------------------
async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb
    sin = math.sin
    sqrt = math.sqrt
    rand = random.random
    uniform = random.uniform
    ticks_diff = lumitron_run.ticks_diff

    ctx.out.hue_guard = True
    ctx.out.clear()

    rcv = lumitron_telemetry.TelemetryReceiver(ctx.param("port", UDP_PORT))
    try:
        geo = None
        lut = None
        vessel_mode = None

        # ---- world state (rebuilt by init_world) ----
        blobs = []      # free blobs [x, y, vx, vy, r, temp, tk, phase, r_base, life]
        pool = []       # anchored [x_anchor, phase, r_base]
        bub = []        # ring of micro bubbles [x0, y, vy, phase, alive]
        glints = []     # [pixel, frames]
        pops = []       # pixels flashing this frame
        zeros = []
        fld = []
        st = {
            "t": 0.0, "swell": 0.0, "sb_state": 0, "sb_t": uniform(SUPER_MIN_S * 0.8, SUPER_MAX_S),
            "sb_blob": None, "fizz_t": uniform(FIZZ_MIN_S * 0.7, FIZZ_MAX_S), "fizz_n": 0, "fizz_next": 0.0,
            "fizz_blob": None, "fizz_cd": 0.0, "bub_t": uniform(2.0, 6.0),
            "supers": 0, "fizzes": 0, "sb_r0": 3.0,
        }

        def init_world():
            nonlocal blobs, pool, bub, glints, pops, zeros, fld
            g = geo
            gc.collect()
            n_free = 3 if g.small else 4
            blobs = []
            pool = []
            n_pool = 1 if g.small else 2
            rsc = g.rsc
            for i in range(n_pool):
                off = 0.0 if n_pool == 1 else (-1.0 if i == 0 else 1.0) * 3.3
                pool.append([g.cx + off, uniform(0.0, 6.28), 3.4 * rsc if n_pool > 1 else 2.2])
            fr = (0.14, 0.4, 0.68, 0.88)
            for i in range(n_free):
                r = uniform(3.2, 4.8) * rsc
                y = g.y0 + 1.0 + fr[i] * (g.H - 3.0)
                x = g.cx + uniform(-0.5, 0.5) * g.wall_at(y)
                t = 0.9 - 0.7 * fr[i]
                blobs.append([x, y, uniform(-0.1, 0.1) * g.sc, (0.5 if i == 0 else 0.0) * g.sc, r, t,
                              uniform(0.8, 1.25), uniform(0.0, 6.28), r, -1.0])
            bub = []
            glints = []
            pops = []
            zeros = [0] * g.ncell
            fld = [0] * g.ncell
            st["sb_blob"] = None
            st["sb_state"] = 0
            st["fizz_n"] = 0
            st["fizz_blob"] = None

        def set_geo(full):
            nonlocal geo, vessel_mode
            geo = None
            gc.collect()
            geo = _Geo(cols, rows, full)
            vessel_mode = full
            init_world()

        # ---- palette / LUT state ----
        pal_key = None
        cap_cols = []
        cur = PALETTES["classic"]
        heater_i = (255, 188, 104)
        cyc = [0, 0.0]          # cycle index, seconds into it
        last_cap_pc = -1.0

        def refresh_palette(name, th, now_s_dt, wax=None, liq=None):
            """Resolve the palette (with the cycle crossfade) and rebuild the LUT when it changed enough."""
            nonlocal pal_key, lut, cur, heater_i
            if name == "cycle":
                cyc[1] += now_s_dt
                if cyc[1] >= CYCLE_S:
                    cyc[1] = 0.0
                    cyc[0] = (cyc[0] + 1) % len(CYCLE)
                a = CYCLE[cyc[0]]
                b = CYCLE[(cyc[0] + 1) % len(CYCLE)]
                m = (cyc[1] - (CYCLE_S - FADE_S)) / FADE_S
                mq = 0 if m <= 0.0 else min(8, int(m * 8.0 + 0.5))
            else:
                a = b = name
                mq = 0
            thq = int(th * 16.0 + 0.5)
            key = (a, b, mq, thq if (a == "thermal" or b == "thermal") else 0, wax, liq)
            if key == pal_key:
                return False
            pal_key = key
            ca = _resolve(a, thq / 16.0)
            if mq:
                cb = _resolve(b, thq / 16.0)
                t = mq / 8.0
                ca = tuple(_mix(ca[i], cb[i], t) for i in range(7))
            if wax is not None or liq is not None:
                ca = _custom(ca, wax, liq)
            cur = ca
            heater_i = (int(ca[6][0]), int(ca[6][1]), int(ca[6][2]))
            lut = None
            lut = _build_lut(cur)
            return True

        def rebuild_caps(pc):
            nonlocal cap_cols
            liq_hi, core_hi, heater = cur[1], cur[5], cur[6]
            out = []
            for o, sh, kind, frac in geo.caps:
                m = _mix(METAL_LO, METAL_HI, sh)
                if kind == 0:   # base: lit from the coil above, strongest on its top row
                    m = _mix(m, heater, min(0.6, pc * 0.55 * frac))
                else:           # top cap: softly under-lit by the wax glow, brightest on its bottom row
                    m = _mix(m, core_hi, 0.42 * (1.0 - frac) + 0.06)
                    m = _mix(m, liq_hi, 0.12)
                out.append((o, _u8(m[0]), _u8(m[1]), _u8(m[2])))
            cap_cols = out

        # ---- helpers using the current geometry ----
        def spawn_bubble(x, y, vy_mul=1.0):
            g = geo
            slot = None
            for b in bub:
                if not b[4]:
                    slot = b
                    break
            if slot is None:
                if len(bub) < MAX_BUBBLES:
                    slot = [0.0, 0.0, 0.0, 0.0, 1]
                    bub.append(slot)
                else:
                    slot = bub[0]
                    for b in bub:
                        if b[1] > slot[1]:
                            slot = b
            slot[0] = x
            slot[1] = y
            slot[2] = (2.4 + 1.6 * rand()) * g.sc * vy_mul
            slot[3] = rand() * 6.28
            slot[4] = 1
            p = int(y + 0.5) * cols + int(x + 0.5)
            if len(glints) < 4:
                glints.append([p, 3])

        def start_fizz():
            cand = [b for b in blobs if b[9] < 0.0 and b[1] > geo.y0 + 2.5]
            if not cand:
                return False
            st["fizz_blob"] = cand[int(rand() * len(cand)) % len(cand)]
            st["fizz_n"] = 3 + int(rand() * 3.0)
            st["fizz_next"] = st["t"]
            st["fizzes"] += 1
            return True

        def start_super():
            low = None
            for b in blobs:
                if b[9] < 0.0 and (low is None or b[1] < low[1]):
                    low = b
            if low is None:
                return
            st["sb_state"] = 1
            st["sb_r0"] = low[8]
            st["sb_blob"] = low
            st["sb_t"] = 0.0
            st["supers"] += 1

        # ---- physics ----
        def step(dt, pe, pc, drag_m, buoy_m, swirl_m, big, bubbles_on):
            g = geo
            t = st["t"] = st["t"] + dt
            sc = g.sc
            cx = g.cx
            y0 = g.y0
            invH = 1.0 / g.H
            th_hot = 0.95 + 0.4 * pc
            kh = 0.5 * (0.5 + pc)
            kc0 = 0.007
            kc1 = 0.5
            drag = 1.5 * drag_m
            buoy = 4.6 * sc * buoy_m
            vmax = 2.0 * sc * (0.7 + 0.5 * pc)
            kw = 7.0
            rsc = g.rsc
            swell = st["swell"]

            # super-blob and fizz timers
            s_state = st["sb_state"]
            if s_state == 0:
                st["sb_t"] -= dt
                if st["sb_t"] <= 0.0:
                    start_super()
            elif s_state == 1:       # the pool swells, then the lowest blob is released as a big glob
                st["sb_t"] += dt
                swell += (1.0 - swell) * dt * 0.7
                sb = st["sb_blob"]
                if sb is not None:
                    sb[8] = 6.2 * rsc
                    sb[5] += (1.3 - sb[5]) * dt * 0.9
                if st["sb_t"] > 5.0:
                    st["sb_state"] = 2
                    st["sb_t"] = 0.0
            elif s_state == 2:       # climbing: satellites when the neck snaps, then the swell relaxes
                swell += (0.0 - swell) * dt * 0.25
                sb = st["sb_blob"]
                if sb is None or sb[1] > y0 + 0.38 * g.H or st["sb_t"] > 40.0:
                    nd = 0
                    for b in blobs:
                        if b[9] >= 0.0:
                            nd += 1
                    for _ in range(1 + int(rand() * 2.0)):
                        if nd < MAX_DROPS:
                            nd += 1
                            r = uniform(1.5, 1.9) * rsc
                            xx = cx + uniform(-1.2, 1.2)
                            blobs.append([xx, y0 + 2.5, uniform(-0.1, 0.1), 0.9 * sc, r, 1.1, 1.0,
                                          rand() * 6.28, r, uniform(9.0, 14.0)])
                    if sb is not None:
                        sb[8] = st["sb_r0"]
                    st["sb_state"] = 3
                    st["sb_t"] = uniform(SUPER_MIN_S, SUPER_MAX_S)
                else:
                    st["sb_t"] += dt
            else:
                swell += (0.0 - swell) * dt * 0.25
                st["sb_t"] -= dt
                if st["sb_t"] <= 0.0:
                    st["sb_state"] = 0
                    st["sb_t"] = 0.0
                    start_super()
            st["swell"] = swell

            if bubbles_on:
                st["fizz_t"] -= dt
                if st["fizz_t"] <= 0.0 and st["fizz_n"] == 0:
                    st["fizz_t"] = uniform(FIZZ_MIN_S, FIZZ_MAX_S)
                    start_fizz()
                if st["fizz_n"] > 0 and t >= st["fizz_next"]:
                    fbl = st["fizz_blob"]
                    if fbl is not None:
                        spawn_bubble(fbl[0] + uniform(-0.6, 0.6), fbl[1] - 0.5 * fbl[4], 1.1)
                    st["fizz_n"] -= 1
                    st["fizz_next"] = t + 0.28 + 0.2 * rand()
                st["bub_t"] -= dt
                if st["bub_t"] <= 0.0:
                    st["bub_t"] = uniform(5.0, 11.0)
                    spawn_bubble(cx + uniform(-3.0, 3.0), y0 + 1.5)
            if st["fizz_cd"] > 0.0:
                st["fizz_cd"] -= dt

            # free blobs
            n = len(blobs)
            dead = None
            for b in blobs:
                x = b[0]
                y = b[1]
                vx = b[2]
                vy = b[3]
                r = b[4]
                life = b[9]
                if life >= 0.0:
                    life -= dt
                    b[9] = life
                    if life <= 0.0 or (y < y0 + 0.45 * r and vy <= 0.05 * sc):
                        if dead is None:
                            dead = []
                        dead.append(b)
                        continue
                    if life < 3.0:
                        b[8] = b[8] * (1.0 - 0.3 * dt / max(0.4, life)) if life > 0.4 else 0.0
                hn = (y - y0 - 0.5) * invH
                if hn < 0.0:
                    hn = 0.0
                elif hn > 1.0:
                    hn = 1.0
                T = b[5]
                # warmed only near the coil, cooling slowly everywhere and fast near the top
                if hn < 0.25:
                    T += (th_hot - T) * kh * b[6] * (1.0 - hn * 4.0) * dt
                if hn > 0.7:
                    q = (hn - 0.7) * 3.33
                    T -= T * (kc0 + kc1 * q * q) * dt
                else:
                    T -= T * kc0 * dt
                b[5] = T
                w = g.wall_at(y)
                rel = (x - cx)
                ay = buoy * (T - 0.5) * (0.82 + 0.1 * r / (3.0 * rsc)) - drag * vy
                ay += 0.5 * sc * pc * buoy_m * (1.0 - 1.7 * abs(rel) / w)
                ax = 0.35 * sc * swirl_m * sin(t * 0.17 + y * 0.31 + b[7]) - 1.3 * vx
                lim = w - r * 0.82
                if rel > lim:
                    ax -= kw * (rel - lim)
                elif rel < -lim:
                    ax -= kw * (rel + lim)
                yb = y0 + 0.62 * r
                if y < yb:
                    ay += kw * 2.0 * (yb - y)
                    vy *= 1.0 - 4.0 * dt
                ym = g.y1 + 0.4 - r * 0.75
                if y > ym:
                    ay -= kw * (y - ym)
                    vy *= 1.0 - 3.0 * dt
                b[2] = vx + ax * dt
                b[3] = vy + ay * dt
            if dead:
                for b in dead:
                    blobs.remove(b)
                    if b is st["sb_blob"]:
                        st["sb_blob"] = None
                    if b is st["fizz_blob"]:
                        st["fizz_blob"] = None
                n = len(blobs)
            # soft repulsion: blobs merge into hourglass necks and separate again instead of fusing for good
            for i in range(n):
                a = blobs[i]
                for j in range(i + 1, n):
                    c = blobs[j]
                    dx = c[0] - a[0]
                    dy = c[1] - a[1]
                    dm = 1.1 * (a[4] + c[4])
                    d2 = dx * dx + dy * dy
                    if d2 < dm * dm:
                        d = sqrt(d2) + 0.001
                        k = 5.0 * (dm - d) / d
                        a[2] -= dx * k * dt
                        a[3] -= dy * k * dt * 0.7
                        c[2] += dx * k * dt
                        c[3] += dy * k * dt * 0.7
            for b in blobs:
                vx = b[2]
                vy = b[3]
                if vy > vmax:
                    vy = vmax
                elif vy < -vmax:
                    vy = -vmax
                if vx > 0.9 * sc:
                    vx = 0.9 * sc
                elif vx < -0.9 * sc:
                    vx = -0.9 * sc
                b[2] = vx
                b[3] = vy
                b[0] += vx * dt
                b[1] += vy * dt
                tr = b[8] * (1.0 + 0.2 * big if b[9] < 0.0 else 1.0)
                b[4] += (tr - b[4]) * 0.4 * dt
                if b[0] != b[0]:
                    b[0] = float(cx)
            # bubbles
            top = g.y1 + 0.3
            for b in bub:
                if b[4]:
                    b[1] += b[2] * dt
                    b[3] += dt * 4.0
                    if b[1] >= top:
                        b[4] = 0
                        pops.append(g.y1 * cols + int(b[0] + 0.5))

        def hdr_and_draw(pe, pc, now_t):
            """Pixel pass: field -> LUT, then glow, glass, caps, coil, bubbles; returns the HDR list."""
            g = geo
            f = fld
            L = lut
            # --- field
            f[:] = zeros
            gx0q = g.xa * 8
            gy0q = g.y0 * 8
            gw = g.gw
            gh = g.gh
            K = _KERNEL
            t = st["t"]
            swell = st["swell"]
            ents = []
            for pb in pool:
                pr = pb[2] * (1.0 + 0.06 * sin(t * 0.9 + pb[1])) * (1.0 + 0.3 * swell) + 0.5 * (pc - 0.5)
                ents.append((pb[0] + 0.7 * sin(t * 0.5 + pb[1] * 1.7), g.y0 + 0.9 + 0.35 * sin(t * 0.7 + pb[1]), pr, 1.0, 1.0))
            sc = g.sc
            for b in blobs:
                if b[4] > 0.2:
                    # stretched with the vertical speed (teardrops when rising), slowly wobbling aspect
                    sv = 1.0 + 0.75 * abs(b[3]) / sc
                    if sv > 1.7:
                        sv = 1.7
                    rt = sqrt(sv)
                    ph = 0.17 * sin(t * 0.45 + b[7])
                    ents.append((b[0], b[1], b[4] * (1.0 + 0.04 * sin(t * 0.7 + b[7])),
                                 (1.0 + ph) / rt, rt * (1.0 - ph)))
            for bx, by, r, ex, ey in ents:
                Rq = int(r * 11.0)           # 1.38 r in 1/8 px
                R2 = Rq * Rq
                inv = (4096 * 63) // R2
                bxq = int(bx * 8.0)
                byq = int(by * 8.0)
                wx = int(256.0 / (ex * ex))
                wy = int(256.0 / (ey * ey))
                hx = int(Rq * ex) + 1
                hy = int(Rq * ey) + 1
                ia = (bxq - hx - gx0q + 15) >> 4
                ib = (bxq + hx - gx0q) >> 4
                ja = (byq - hy - gy0q + 15) >> 4
                jb = (byq + hy - gy0q) >> 4
                if ia < 0:
                    ia = 0
                if ib >= gw:
                    ib = gw - 1
                if ja < 0:
                    ja = 0
                if jb >= gh:
                    jb = gh - 1
                qx0 = gx0q + 16 * ia - bxq
                qy = gy0q + 16 * ja - byq
                for j in range(ja, jb + 1):
                    dy2 = (qy * qy * wy) >> 8
                    row = j * gw
                    qx = qx0
                    for i in range(ia, ib + 1):
                        d2 = ((qx * qx * wx) >> 8) + dy2
                        if d2 < R2:
                            f[row + i] += K[(d2 * inv) >> 12]
                        qx += 16
                    qy += 16
            for i in range(g.ncell):
                if f[i] > 255:
                    f[i] = 255
            # --- liquid + wax
            for o, a, b, c, d, lo in g.px:
                k = lo + ((f[a] + f[b] + f[c] + f[d]) >> 3) * 3
                fb[o] = L[k]
                fb[o + 1] = L[k + 1]
                fb[o + 2] = L[k + 2]
            hr, hg, hb = heater_i
            hdr = []
            # --- coil glow on the first wax rows
            ga = int(10 + 46 * pc)
            for o, wq in g.glow:
                al = (wq * ga) >> 8
                v = fb[o]
                fb[o] = v + (((hr - v) * al) >> 8)
                v = fb[o + 1]
                fb[o + 1] = v + (((hg - v) * al) >> 8)
                v = fb[o + 2]
                fb[o + 2] = v + (((hb - v) * al) >> 8)
            # --- glass edges and the specular streak
            gr, gg, gb = GLASS
            for o in g.edge_l:
                v = fb[o]
                fb[o] = v + (((gr - v) * 70) >> 8)
                v = fb[o + 1]
                fb[o + 1] = v + (((gg - v) * 70) >> 8)
                v = fb[o + 2]
                fb[o + 2] = v + (((gb - v) * 70) >> 8)
            for o in g.edge_r:
                v = fb[o]
                fb[o] = v + (((gr - v) * 34) >> 8)
                v = fb[o + 1]
                fb[o + 1] = v + (((gg - v) * 34) >> 8)
                v = fb[o + 2]
                fb[o + 2] = v + (((gb - v) * 34) >> 8)
            sr, sg, sb_ = SPEC
            for o, al in g.spec:
                v = fb[o]
                fb[o] = v + (((sr - v) * al) >> 8)
                v = fb[o + 1]
                fb[o + 1] = v + (((sg - v) * al) >> 8)
                v = fb[o + 2]
                fb[o + 2] = v + (((sb_ - v) * al) >> 8)
            # --- caps
            for o, r_, g_, b_ in cap_cols:
                fb[o] = r_
                fb[o + 1] = g_
                fb[o + 2] = b_
            # --- coil (row y0) + HDR: width and intensity track the heater power
            pk = 60.0 + 150.0 * (pc - 0.2) / 0.8 if pc > 0.2 else 60.0
            hn = max(hr, hg, hb)
            hcr, hcg, hcb = hr / hn, hg / hn, hb / hn
            if g.full:
                hwc = cols * 0.5 * (0.35 + 0.65 * pc)
            else:
                hwc = (1.6 + 1.4 * pc) if g.small else (3.0 + 2.0 * pc)
            hdr_w = (1.4 + 1.2 * pc) if g.small else (3.2 + 1.6 * pc)
            cscale = 0.45 + 0.4 * pc
            for p, o, dx in g.coil:
                if dx < 0:
                    dx = -dx
                if g.full:
                    w = 1.0 - 0.6 * (dx / (cols * 0.5)) ** 1.5
                else:
                    w = hwc + 0.5 - dx
                    if w > 1.0:
                        w = 1.0
                if w <= 0.0:
                    continue
                s = cscale * (0.55 + 0.45 * w)
                fb[o] = _u8(hr * s)
                fb[o + 1] = _u8(hg * s)
                fb[o + 2] = _u8(hb * s)
                if dx <= hdr_w:
                    e = pk * (0.45 + 0.55 * w) * (0.9 + 0.1 * sin(now_t * 5.0 + dx))
                    if g.small:
                        e *= 0.8
                    hdr.append((p, int(e * hcr), int(e * hcg), int(e * hcb)))
            # --- hottest wax pixels touching the coil
            want = 2 + int(2.0 * pc)
            if g.full:
                want = 3
            best = []
            for p, a, b, c, d in g.wax_row:
                v = (f[a] + f[b] + f[c] + f[d]) >> 3
                if v >= 44:
                    best.append((v, p))
            if best:
                best.sort()
                for v, p in best[-want:]:
                    e = pk * 0.5 * (v - 40) / 87.0
                    hdr.append((p, int(e * hcr), int(e * hcg), int(e * hcb)))
            # --- bubbles, glints, pops
            br, bg, bb = BUBBLE
            cxi = g.cx
            for b in bub:
                if b[4]:
                    x = int(b[0] + 0.45 * sin(b[3]) + 0.5)
                    y = int(b[1] + 0.5)
                    if y > g.y1 or y < g.y0:
                        continue
                    if abs(x - cxi) > g.hw[y]:
                        continue
                    o = (y * cols + x) * 3
                    v = fb[o]
                    fb[o] = v + (((br - v) * 190) >> 8)
                    v = fb[o + 1]
                    fb[o + 1] = v + (((bg - v) * 190) >> 8)
                    v = fb[o + 2]
                    fb[o + 2] = v + (((bb - v) * 190) >> 8)
            if pops:
                for p in pops:
                    o = p * 3
                    fb[o] = br
                    fb[o + 1] = bg
                    fb[o + 2] = bb
                del pops[:]
            if glints:
                keep = []
                for gl in glints:
                    hdr.append((gl[0], int(120 * hcr), int(120 * hcg), int(112 * hcb)))
                    gl[1] -= 1
                    if gl[1] > 0:
                        keep.append(gl)
                glints[:] = keep
            return hdr

        # ================= setup =================
        ctx.lava = lambda: (blobs, pool, bub, glints, st)   # introspection for tools/check_runtime.py
        want_full = ctx.param("vessel", "bottle") == "full"
        set_geo(want_full)
        pc0 = 0.55
        th_v = 0.45
        refresh_palette("classic", th_v, 0.0)
        rebuild_caps(pc0)
        last_cap_pc = pc0
        # settle the first seconds so frame 0 already shows blobs mid-bottle and one detaching
        for _ in range(150):
            step(0.04, pc0, pc0, 1.0, 1.0, 1.0, 0.0, False)
        st["t"] = 0.0

        last_ms = ctx.now_ms()
        lk = 0.0           # live blend 0..1
        cpu_e = 0.3
        temp_live = None
        th_live = 0.45
        tl = 0.0           # temperature-live blend
        hot_ema = 0.0
        net_ema = 0.0
        net_total = 0.0
        pal_opt = None
        frame = 0
        sig = 0.0

        while True:
            now = ctx.now_ms()
            dt_ms = ticks_diff(now, last_ms)
            if dt_ms <= 0:
                dt_ms = FRAME_MS
            elif dt_ms > 200:
                dt_ms = 200
            last_ms = now
            frame += 1

            # live options (malformed values fall back to the defaults)
            opt_full = ctx.param("vessel", "bottle") == "full"
            if opt_full != vessel_mode:
                set_geo(opt_full)
                pal_key = None
                last_cap_pc = -1.0
            pal = ctx.param("palette", "classic")
            if pal not in PALETTE_NAMES:
                pal = "classic"
            link = ctx.param("pc_link", True) not in (False, 0, "0", "false")
            heat = _num(ctx.param("heat", 1.0), 1.0, 0.4, 2.0)
            vk = ctx.param("viscosity", "normal")
            visc = VISCOSITY.get(vk, VISCOSITY["normal"]) if isinstance(vk, str) else VISCOSITY["normal"]
            bubbles_on = ctx.param("bubbles", True) not in (False, 0, "0", "false")
            spd = _num(ctx.param("speed", 1.0), 1.0, 0.1, 2.5)
            dt = dt_ms / 1000.0
            sdt = dt * spd
            if sdt > 0.1:
                sdt = 0.1

            # telemetry
            s = rcv.poll(now)
            live = bool(link and rcv.is_live(now))
            if s is not None and link:
                cpu_t = s[0]
                if rcv.packets_received <= 1 and lk < 0.01:
                    cpu_e = cpu_t
                temp_live = s[1]
                tot = s[2] + s[3]
                if bubbles_on and tot > net_ema * 1.8 + 150.0:
                    nb_ = 1 + min(2, int((tot - net_ema) / (net_ema + 600.0)))
                    for _ in range(nb_):
                        spawn_bubble(geo.cx + uniform(-3.0, 3.0), geo.y0 + 1.5)
                    if tot > 15000.0 and tot > net_ema * 4.0 and st["fizz_cd"] <= 0.0 and st["fizz_n"] == 0:
                        if start_fizz():
                            st["fizz_cd"] = 20.0
                net_ema += 0.2 * (tot - net_ema)
                sig = cpu_t
            if live:
                cpu_e += 0.08 * (sig - cpu_e)
                lk += 0.08 * (1.0 - lk)
            else:
                lk += 0.02 * (0.0 - lk)
                if lk < 0.002:
                    lk = 0.0
            # heater power
            t = st["t"]
            p_virt = 0.55 + 0.14 * sin(t * 0.1186) + 0.06 * sin(t * 0.3696 + 1.3)
            p_live = 0.28 + 0.72 * cpu_e
            pw = p_virt + (p_live - p_virt) * lk
            pe = pw * heat
            pc = pe if pe < 1.0 else 1.0
            hot_ema += ((cpu_e if live else 0.0) - hot_ema) * sdt / 8.0
            big = (hot_ema - 0.85) / 0.10
            big = 0.0 if big < 0.0 else (1.0 if big > 1.0 else big)
            # virtual thermal model (20 s inertia) or the PC's CPU temperature
            th_tar = (pw - 0.25) / 0.75
            th_tar = 0.0 if th_tar < 0.0 else (1.0 if th_tar > 1.0 else th_tar)
            th_v += (th_tar - th_v) * sdt / 20.0
            if live and temp_live is not None:
                if tl < 0.01:
                    th_live = th_v
                tl += 0.008 * (1.0 - tl) + 0.0005
                th_t = (temp_live - 30.0) / 55.0
                th_t = 0.0 if th_t < 0.0 else (1.0 if th_t > 1.0 else th_t)
                th_live += 0.01 * (th_t - th_live)
            else:
                tl += 0.01 * (0.0 - tl)
            th = th_v + (th_live - th_v) * tl

            step(sdt, pe, pc, visc[0], visc[1], visc[2], big, bubbles_on)
            if refresh_palette(pal, th, sdt, _rgb(ctx.param("wax_color")), _rgb(ctx.param("liquid_color"))) or abs(pc - last_cap_pc) > 0.06:
                rebuild_caps(pc)
                last_cap_pc = pc

            hdr = hdr_and_draw(pe, pc, now * 0.001)
            ctx.out.hdr = hdr
            if frame % 30 == 1:
                ctx.status("lava heat %.2f %s th %.2f blobs %d bubbles %d" % (
                    pc, "live" if live else "solo", th, len(blobs) + len(pool), len(bub)))
            await ctx.present()
    finally:
        rcv.close()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
