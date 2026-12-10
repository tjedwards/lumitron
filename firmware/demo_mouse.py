"""
demo_mouse.py -- Sparkling mouse trails driven by the PC's mouse (async scene).

The PC companion (host/, `lumitron daemon`) streams coalesced relative mouse motion over UDP
while its mouse tracking is on; this scene steers a glowing comet head with it,
leaving luminous trails and twinkling stardust that fade slowly.

Controls (on the PC's mouse):
  - Move:         steer the comet head (trail + sparkles in its wake)
  - Left click:   radiant sparkle starburst at the cursor, with a few HDR core sparks
                  (pinpoints far above the scene's brightness) lingering at its center
  - Right click:  next color palette (Starlight, Aurora, Ember, Prism)
  - Middle click: clear the trails
  - Scroll wheel: shift the trail hue along the palette

Mouse protocol (UDP port 5005, lumitron_mouse.MouseReceiver):
  PC -> panel   b"M dx dy wheel buttons clicks\\n"  (evdev counts, +dy = down)
  PC -> panel   b"BPING\\n"   discovery probe
  panel -> PC   b"BPONG\\n"   (plain: lumitron_host.mouse accepts any reply starting with
                BPONG; the coordinator's own "BPONG C ..." lives on UDP 5007)
The socket is closed in `finally:`, so switching scenes frees the port.

Offline fallback: when no mouse packet has arrived for OFFLINE_MS (3 s: PC asleep or
link lost) the cursor detaches and drifts around the panel, bouncing off the edges and
throwing a small spark burst at each hit; trail and stardust keep decaying as usual and
the cursor stays lit (no fade to a dark panel). The first packet that arrives hands
control straight back to the PC from the current bounce position (no jump).

Pixel work: the persistent trail is Q8 fixed point (0..65280 per channel). Two
kernels (@micropython.viper, each self-tested against its Python twin) decay it
straight into ctx.fb and add the integer sparkle pool on top; the cursor head is
added in Python. lumitron_out does LUT / brightness / ACL / write. The burst's HDR core
sparks (a small Python list) add their normal glow to ctx.fb and hand their PWM peaks
to out.hdr, which lumitron_out raises above the LUT peak inside the current budget
(scaled by the HDR brightness setting; 0 leaves only the normal glow).

Runs standalone (`mpremote run demo_mouse.py`, `python3 demo_mouse.py`; on the
desktop it listens on 127.0.0.1:5005) or as the coordinator scene "mouse".
Needs WiFi (lumitron_net; instant if the coordinator is already connected).

Params (ctx.params): brightness (0.12), gamma (2.2), port (5005), palette (index
or name, 0), sens (mouse sensitivity multiplier, 1.0), decay (trail decay per
frame in 1/256, 246), offline_ms (silence before the bounce fallback, 3000; 0 = never).
"""

import math
import random
from array import array

import lumitron_mouse
import lumitron_net
import lumitron_run
from lumitron_run import ticks_diff

try:
    import micropython  # noqa: F401
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False

TITLE = "SPARKLING MOUSE TRAILS"
BRIGHTNESS = 0.12          # legacy look was 0.02 on a linear LUT; gamma 2.2 keeps the same faint tails
GAMMA = 2.2
FRAME_MS = 25              # ~40 FPS (the legacy loop ran flat out at roughly this rate)
UDP_PORT = lumitron_mouse.DEFAULT_UDP_PORT

SENS = 0.020               # panel cells per raw evdev count on an 11x16 panel (scaled to the panel)
TRAIL_DECAY_Q8 = 246       # 246/256 ~= 0.961 per frame (~2.5-3.5 s slow fade)
TRAIL_MAX = 65280          # 255 << 8
CURSOR_IDLE_FADE_MS = 2800
OFFLINE_MS = 3000          # no packet for this long -> the cursor bounces on its own
BOUNCE_VX = 0.085          # offline drift in cells per frame on an 11x16 panel (scaled to the panel)
BOUNCE_VY = 0.062          # (different per axis so the path does not retrace itself)
WIFI_RECHECK_FRAMES = 80   # re-check a failed WiFi link (red dot) every ~2 s

HDR_SPARK_PEAK = 230       # PWM level (0..255, linear) of an HDR core spark's brightest channel
HDR_BURST = (3, 5)         # HDR core sparks per left-click burst (low-res, high-res panels)
HDR_SPARKS_MAX = 12        # live HDR sparks at most (rapid clicks drop the oldest)
HDR_DRAG = 0.93            # velocity kept per frame: they drift under a cell from the center

SIN_LUT_Q8 = array("i", [int(round(math.sin(i * 2.0 * math.pi / 256.0) * 256.0)) for i in range(256)])


def _build_gradient(stops):
    pr = bytearray(64)
    pg = bytearray(64)
    pb = bytearray(64)
    for i in range(64):
        u = i / 63.0
        for s_idx in range(len(stops) - 1):
            t0, c0 = stops[s_idx]
            t1, c1 = stops[s_idx + 1]
            if u <= t1 or s_idx == len(stops) - 2:
                f = 0.0 if t1 <= t0 else (u - t0) / (t1 - t0)
                if f < 0.0:
                    f = 0.0
                elif f > 1.0:
                    f = 1.0
                pr[i] = int(c0[0] + (c1[0] - c0[0]) * f + 0.5)
                pg[i] = int(c0[1] + (c1[1] - c0[1]) * f + 0.5)
                pb[i] = int(c0[2] + (c1[2] - c0[2]) * f + 0.5)
                break
    return pr, pg, pb


PALETTES = (
    (
        "starlight",
        _build_gradient((
            (0.00, (40, 225, 255)),   # Electric Cyan
            (0.33, (70, 130, 255)),   # Cobalt Star
            (0.66, (185, 85, 255)),   # Orchid Violet
            (1.00, (40, 225, 255)),   # Wrap back cleanly
        )),
        (255, 245, 215),              # Warm Diamond Sparkle Glint
    ),
    (
        "aurora",
        _build_gradient((
            (0.00, (45, 255, 165)),   # Boreal Mint
            (0.35, (30, 210, 235)),   # Polar Aqua
            (0.70, (140, 105, 255)),  # Twilight Indigo
            (1.00, (45, 255, 165)),
        )),
        (225, 255, 245),              # Pale Starlight Glint
    ),
    (
        "ember",
        _build_gradient((
            (0.00, (255, 195, 40)),   # Warm Gold
            (0.35, (255, 85, 30)),    # Coral Flame
            (0.70, (255, 45, 145)),   # Rose Magenta
            (1.00, (255, 195, 40)),
        )),
        (255, 245, 200),              # Champagne Sparkle Glint
    ),
    (
        "prism",
        _build_gradient((
            (0.00, (255, 55, 95)),
            (0.20, (255, 190, 35)),
            (0.40, (60, 255, 120)),
            (0.60, (35, 215, 255)),
            (0.80, (175, 75, 255)),
            (1.00, (255, 55, 95)),
        )),
        (255, 255, 255),              # Pure White Prism Glint
    ),
)


def palette_index(p):
    """Palette param: index or name -> index (unknown -> 0)."""
    if isinstance(p, int) and not isinstance(p, bool):
        return p % len(PALETTES)
    if isinstance(p, str):
        p = p.lower()
        for i, pal in enumerate(PALETTES):
            if pal[0] == p:
                return i
    return 0


# =============================================================================
# Decay kernel: trail *= decay (floor to 0 below 0.75 levels), fb = trail >> 8.
# par  = array("i", [num_pixels, decay_q8])
# bufs = (trail_r, trail_g, trail_b (array "H"), fb (RGB bytes, row-major))
# =============================================================================
def _decay_py(par, bufs):
    n = par[0]
    k = par[1]
    tr, tg, tb, fb = bufs
    px = 0
    o = 0
    while px < n:
        vr = tr[px]
        vg = tg[px]
        vb = tb[px]
        if vr | vg | vb:
            vr = (vr * k) >> 8
            vg = (vg * k) >> 8
            vb = (vb * k) >> 8
            if vr < 192:
                vr = 0
            if vg < 192:
                vg = 0
            if vb < 192:
                vb = 0
            tr[px] = vr
            tg[px] = vg
            tb[px] = vb
            fb[o] = vr >> 8
            fb[o + 1] = vg >> 8
            fb[o + 2] = vb >> 8
        else:
            fb[o] = 0
            fb[o + 1] = 0
            fb[o + 2] = 0
        px += 1
        o += 3


def _build_decay():
    if not IS_MICROPYTHON:
        return _decay_py, "python"
    try:
        import micropython

        @micropython.viper
        def _decay_viper(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821 (viper builtins)
            n = int(par[0])
            k = int(par[1])
            tr = ptr16(bufs[0])  # noqa: F821
            tg = ptr16(bufs[1])  # noqa: F821
            tb = ptr16(bufs[2])  # noqa: F821
            fb = ptr8(bufs[3])  # noqa: F821
            px = 0
            o = 0
            while px < n:
                vr = int(tr[px])
                vg = int(tg[px])
                vb = int(tb[px])
                if (vr | vg | vb) != 0:
                    vr = (vr * k) >> 8
                    vg = (vg * k) >> 8
                    vb = (vb * k) >> 8
                    if vr < 192:
                        vr = 0
                    if vg < 192:
                        vg = 0
                    if vb < 192:
                        vb = 0
                    tr[px] = vr
                    tg[px] = vg
                    tb[px] = vb
                    fb[o] = vr >> 8
                    fb[o + 1] = vg >> 8
                    fb[o + 2] = vb >> 8
                else:
                    fb[o] = 0
                    fb[o + 1] = 0
                    fb[o + 2] = 0
                px += 1
                o += 3

        # Self-test against the Python kernel
        # (full range incl. 65280, the 192 floor, all-zero pixels over a stale fb)
        n = 48
        vals = [(i * 1637 + 11) % (TRAIL_MAX + 1) for i in range(n * 3)]
        for i in range(0, n * 3, 7):
            vals[i] = 190 + (i & 7)
        for i in range(0, n * 3, 11):
            vals[i] = TRAIL_MAX
        for px in (3, 17, 30):
            vals[px] = vals[n + px] = vals[2 * n + px] = 0
        sets = []
        for _ in range(2):
            sets.append((array("H", vals[0:n]), array("H", vals[n:2 * n]),
                         array("H", vals[2 * n:3 * n]), bytearray([0xA5] * (n * 3))))
        par = array("i", [n, TRAIL_DECAY_Q8])
        _decay_viper(par, sets[0])
        _decay_py(par, sets[1])
        for a, b in zip(sets[0], sets[1]):
            if a != b:
                raise ValueError("mouse decay kernel self-test mismatch")
        return _decay_viper, "viper"
    except Exception as e:
        print("[demo_mouse] viper kernel unavailable (%s); using Python" % e)
        return _decay_py, "python"


DECAY, KERNEL_NAME = _build_decay()


# =============================================================================
# Sparkle kernel: advance every live sparkle and add it (saturating) on top of fb.
# Integer state (no float boxing on the board): one array("i") pool, SP_NF ints per slot:
#   0 life (0 = free)  1 65536 // max_life  2 x  3 y  4 vx  5 vy (Q12 cells)
#   6 twinkle phase  7 twinkle speed  8 r  9 g  10 b  11 glint flag
# par  = array("i", [slots, cols, rows])
# bufs = (pool, SIN_LUT_Q8, fb)
# =============================================================================
SP_NF = 12
SP_DRAG_Q8 = 241           # 241/256 ~= 0.94 velocity kept per frame (gentle air drag)


def _sparkle_py(par, bufs):
    m = par[0]
    cols = par[1]
    rows = par[2]
    sp, sl, fb = bufs
    i = 0
    while i < m:
        b = i * SP_NF
        life = sp[b]
        if life > 0:
            life -= 1
            sp[b] = life
            if life > 0:
                vx = sp[b + 4]
                vy = sp[b + 5]
                x = sp[b + 2] + vx
                y = sp[b + 3] + vy
                sp[b + 2] = x
                sp[b + 3] = y
                # drag rounds toward zero, so negative velocities settle at 0 too
                sp[b + 4] = (vx * SP_DRAG_Q8) >> 8 if vx >= 0 else -((-vx * SP_DRAG_Q8) >> 8)
                sp[b + 5] = (vy * SP_DRAG_Q8) >> 8 if vy >= 0 else -((-vy * SP_DRAG_Q8) >> 8)
                ph = (sp[b + 6] + sp[b + 7]) & 255
                sp[b + 6] = ph
                sx = (x + 2048) >> 12
                sy = (y + 2048) >> 12
                if sx >= 0 and sx < cols and sy >= 0 and sy < rows:
                    frac = (life * sp[b + 1]) >> 8                    # 0..256
                    env = (frac * (115 + ((141 * frac) >> 8))) >> 8   # f * (0.45 + 0.55 f)
                    t = (sl[ph] + 256) >> 1                           # twinkle 0..256
                    if sp[b + 11]:
                        tw = 64 + ((192 * ((t * t) >> 8)) >> 8)       # glints flash sharper
                    else:
                        tw = 115 + ((141 * t) >> 8)
                    k = (env * tw) >> 8
                    if k > 7:
                        o = (sy * cols + sx) * 3
                        v = fb[o] + ((sp[b + 8] * k) >> 8)
                        fb[o] = 255 if v > 255 else v
                        v = fb[o + 1] + ((sp[b + 9] * k) >> 8)
                        fb[o + 1] = 255 if v > 255 else v
                        v = fb[o + 2] + ((sp[b + 10] * k) >> 8)
                        fb[o + 2] = 255 if v > 255 else v
        i += 1


def _build_sparkle():
    if not IS_MICROPYTHON:
        return _sparkle_py
    try:
        import micropython

        @micropython.viper
        def _sparkle_viper(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821 (viper builtins)
            m = int(par[0])
            cols = int(par[1])
            rows = int(par[2])
            sp = ptr32(bufs[0])  # noqa: F821
            sl = ptr32(bufs[1])  # noqa: F821
            fb = ptr8(bufs[2])  # noqa: F821
            i = 0
            while i < m:
                b = i * 12
                life = int(sp[b])
                if life > 0:
                    life -= 1
                    sp[b] = life
                    if life > 0:
                        vx = int(sp[b + 4])
                        vy = int(sp[b + 5])
                        x = int(sp[b + 2]) + vx
                        y = int(sp[b + 3]) + vy
                        sp[b + 2] = x
                        sp[b + 3] = y
                        if vx >= 0:
                            sp[b + 4] = (vx * 241) >> 8
                        else:
                            sp[b + 4] = 0 - (((0 - vx) * 241) >> 8)
                        if vy >= 0:
                            sp[b + 5] = (vy * 241) >> 8
                        else:
                            sp[b + 5] = 0 - (((0 - vy) * 241) >> 8)
                        ph = (int(sp[b + 6]) + int(sp[b + 7])) & 255
                        sp[b + 6] = ph
                        sx = (x + 2048) >> 12
                        sy = (y + 2048) >> 12
                        if sx >= 0 and sx < cols and sy >= 0 and sy < rows:
                            frac = (life * int(sp[b + 1])) >> 8
                            env = (frac * (115 + ((141 * frac) >> 8))) >> 8
                            t = (int(sl[ph]) + 256) >> 1
                            if int(sp[b + 11]) != 0:
                                tw = 64 + ((192 * ((t * t) >> 8)) >> 8)
                            else:
                                tw = 115 + ((141 * t) >> 8)
                            k = (env * tw) >> 8
                            if k > 7:
                                o = (sy * cols + sx) * 3
                                v = int(fb[o]) + ((int(sp[b + 8]) * k) >> 8)
                                if v > 255:
                                    v = 255
                                fb[o] = v
                                v = int(fb[o + 1]) + ((int(sp[b + 9]) * k) >> 8)
                                if v > 255:
                                    v = 255
                                fb[o + 1] = v
                                v = int(fb[o + 2]) + ((int(sp[b + 10]) * k) >> 8)
                                if v > 255:
                                    v = 255
                                fb[o + 2] = v
                i += 1

        # Self-test against the Python kernel: drift both ways, drag of negative
        # velocities, off-panel sparkles, glints, expiry and saturation over a bright fb
        cols, rows, m = 5, 7, 10
        init = []
        for i in range(m):
            life = 1 + (i * 7) % 40
            init += [life if i != 4 else 0, 65536 // max(1, life), (i * 2333) % (cols * 4096),
                     (i * 3121) % (rows * 4096) if i != 7 else -3000,  # 7: below the panel
                     (i * 97) % 600 - 300, 250 - (i * 61) % 500, (i * 37) & 255,
                     14 + i, (i * 53) & 255, (i * 101) & 255, 255 - i, i & 1]
        runs = []
        for _ in range(2):
            runs.append((array("i", init), SIN_LUT_Q8,
                         bytearray([(j * 29) & 255 for j in range(cols * rows * 3)])))
        par = array("i", [m, cols, rows])
        for _ in range(3):
            _sparkle_viper(par, runs[0])
            _sparkle_py(par, runs[1])
        if runs[0][0] != runs[1][0] or runs[0][2] != runs[1][2]:
            raise ValueError("mouse sparkle kernel self-test mismatch")
        return _sparkle_viper
    except Exception as e:
        print("[demo_mouse] viper sparkle kernel unavailable (%s); using Python" % e)
        return _sparkle_py


SPARKLE = _build_sparkle()
SPAWN_SCAN = 8             # free-slot search length before recycling the next slot


# =============================================================================
# Trail canvas + sparkle pool (per run, sized from the panel)
# =============================================================================
class Canvas:
    def __init__(self, cols, rows):
        self.cols = cols
        self.rows = rows
        n = cols * rows
        self.n = n
        self.high_res = cols >= 20 and rows >= 28
        self.tr = array("H", [0] * n)
        self.tg = array("H", [0] * n)
        self.tb = array("H", [0] * n)
        self.max_sparkles = 64 if self.high_res else 32
        self.sp = array("i", [0] * (self.max_sparkles * SP_NF))  # see the sparkle kernel
        self.sp_par = array("i", [self.max_sparkles, cols, rows])
        self.cursor = 0
        # HDR core sparks: [x, y, vx, vy, life, 1/max_life, phase, speed, pwm r, g, b, srgb r, g, b]
        self.hdr_sp = []

    def clear(self):
        for i in range(self.n):
            self.tr[i] = 0
            self.tg[i] = 0
            self.tb[i] = 0
        for i in range(0, self.max_sparkles * SP_NF, SP_NF):
            self.sp[i] = 0
        self.hdr_sp = []

    def splat(self, fx, fy, r, g, b, strength):
        """Sub-pixel bilinear deposit of weighted glow into the Q8 trail (integer weights)."""
        if fx < 0.0 or fy < 0.0:
            return
        ix = int(fx)
        iy = int(fy)
        tx = int((fx - ix) * 256.0)
        ty = int((fy - iy) * 256.0)
        s = int(strength * 256.0)
        wy0 = (s * (256 - ty)) >> 8
        wy1 = (s * ty) >> 8
        cols = self.cols
        rows = self.rows
        tr = self.tr
        tg = self.tg
        tb = self.tb
        x1 = ix + 1 < cols
        for yy, wy in ((iy, wy0), (iy + 1, wy1)):
            if yy >= rows or wy <= 0:
                continue
            px = yy * cols + ix
            w = (wy * (256 - tx)) >> 8
            if w > 0 and ix < cols:
                v = tr[px] + r * w
                tr[px] = TRAIL_MAX if v > TRAIL_MAX else v
                v = tg[px] + g * w
                tg[px] = TRAIL_MAX if v > TRAIL_MAX else v
                v = tb[px] + b * w
                tb[px] = TRAIL_MAX if v > TRAIL_MAX else v
            w = (wy * tx) >> 8
            if w > 0 and x1:
                px += 1
                v = tr[px] + r * w
                tr[px] = TRAIL_MAX if v > TRAIL_MAX else v
                v = tg[px] + g * w
                tg[px] = TRAIL_MAX if v > TRAIL_MAX else v
                v = tb[px] + b * w
                tb[px] = TRAIL_MAX if v > TRAIL_MAX else v

    def spawn(self, x, y, vx, vy, r, g, b, life_min=36, life_max=82, is_glint=0):
        # Prefer a free slot near the ring cursor; otherwise recycle the cursor's own
        # slot (the oldest spawn in ring order)
        sp = self.sp
        m = self.max_sparkles
        start = self.cursor
        c = start
        slot = -1
        for _ in range(SPAWN_SCAN):
            cand = c
            c = (c + 1) % m
            if sp[cand * SP_NF] == 0:
                slot = cand
                break
        if slot < 0:
            slot = start
            c = (start + 1) % m
        self.cursor = c
        life = random.randint(life_min, life_max)
        o = slot * SP_NF
        sp[o] = life
        sp[o + 1] = 65536 // life
        sp[o + 2] = int(x * 4096.0)
        sp[o + 3] = int(y * 4096.0)
        sp[o + 4] = int(vx * 4096.0)
        sp[o + 5] = int(vy * 4096.0)
        sp[o + 6] = random.randint(0, 255)
        sp[o + 7] = random.randint(14, 28)
        sp[o + 8] = r
        sp[o + 9] = g
        sp[o + 10] = b
        sp[o + 11] = is_glint

    def burst(self, cx, cy, pal, glint_rgb, hue_f):
        pr, pg, pb = pal
        count = 20 if self.high_res else 12
        gr, gg, gb = glint_rgb
        for i in range(count):
            ang = (i / float(count)) * 6.283185 + random.uniform(-0.18, 0.18)
            spd = random.uniform(0.08, 0.28) * (1.25 if self.high_res else 0.9)
            ci = int((hue_f + i * 2.5) % 64)
            if i % 3 == 0:
                self.spawn(cx, cy, math.cos(ang) * spd, math.sin(ang) * spd, gr, gg, gb,
                           life_min=42, life_max=96, is_glint=1)
            else:
                self.spawn(cx, cy, math.cos(ang) * spd, math.sin(ang) * spd, pr[ci], pg[ci], pb[ci],
                           life_min=42, life_max=96, is_glint=0)
        self.splat(cx, cy, gr, gg, gb, 0.95)  # soft flash at the epicenter

        # HDR core: a short flash on the epicenter plus a few pinpoints that drift slowly
        # and twinkle out near the center (depth and contrast against the dim cloud)
        ci = int(hue_f) & 63
        tint = ((gr + pr[ci]) >> 1, (gg + pg[ci]) >> 1, (gb + pb[ci]) >> 1)
        spd_k = 1.25 if self.high_res else 0.9
        for i in range(HDR_BURST[1] if self.high_res else HDR_BURST[0]):
            if i == 0:
                self.hdr_spawn(cx, cy, 0.0, 0.0, random.randint(14, 20), glint_rgb)
            else:
                ang = random.uniform(0.0, 6.283185)
                spd = random.uniform(0.015, 0.06) * spd_k
                self.hdr_spawn(cx, cy, math.cos(ang) * spd, math.sin(ang) * spd,
                               random.randint(26, 54), glint_rgb if i & 1 else tint)

    def hdr_spawn(self, x, y, vx, vy, life, rgb):
        hs = self.hdr_sp
        if len(hs) >= HDR_SPARKS_MAX:
            del hs[0]
        r, g, b = rgb
        hs.append([x, y, vx, vy, life, 1.0 / life, random.randint(0, 255), random.randint(18, 34),
                   HDR_SPARK_PEAK * (r / 255.0) ** 2.2, HDR_SPARK_PEAK * (g / 255.0) ** 2.2,
                   HDR_SPARK_PEAK * (b / 255.0) ** 2.2, r, g, b])

    def draw_hdr(self, fb):
        """Advance the HDR core sparks, add their normal glow to fb, and return this frame's
        out.hdr list [(pixel, r, g, b PWM)] (None when there are none)."""
        hs = self.hdr_sp
        if not hs:
            return None
        cols = self.cols
        rows = self.rows
        hl = []
        keep = []
        for s in hs:
            life = s[4] - 1
            if life <= 0:
                continue
            s[4] = life
            x = s[0] + s[2]
            y = s[1] + s[3]
            s[0] = x
            s[1] = y
            s[2] *= HDR_DRAG
            s[3] *= HDR_DRAG
            ph = (s[6] + s[7]) & 255
            s[6] = ph
            keep.append(s)
            if x < -0.5 or y < -0.5:
                continue
            sx = int(x + 0.5)
            sy = int(y + 0.5)
            if sx >= cols or sy >= rows:
                continue
            f = life * s[5]                                   # 1 -> 0 over its life
            t = (SIN_LUT_Q8[ph] + 256) * 0.001953125          # twinkle 0..1
            k = f * f * (0.5 + 0.5 * t * t)                   # sharp attack, quick falloff
            p = sy * cols + sx
            add_px(fb, p * 3, int(s[11] * k), int(s[12] * k), int(s[13] * k))
            hl.append((p, int(s[8] * k), int(s[9] * k), int(s[10] * k)))
        self.hdr_sp = keep
        return hl

    def edge_sparks(self, x, y, nx, ny, pal, glint_rgb, hue_f):
        """Small spark burst where the bouncing cursor hit an edge; (nx, ny) is the inward normal."""
        pr, pg, pb = pal
        gr, gg, gb = glint_rgb
        count = 8 if self.high_res else 5
        for i in range(count):
            spd = random.uniform(0.05, 0.18)
            side = random.uniform(-0.12, 0.12)
            vx = nx * spd + (side if nx == 0 else 0.0)
            vy = ny * spd + (side if ny == 0 else 0.0)
            if i % 3 == 0:
                self.spawn(x, y, vx, vy, gr, gg, gb, life_min=30, life_max=66, is_glint=1)
            else:
                ci = int((hue_f + i * 3.0) % 64) & 63
                self.spawn(x, y, vx, vy, pr[ci], pg[ci], pb[ci], life_min=30, life_max=66, is_glint=0)
        self.splat(x, y, gr, gg, gb, 0.5)

    def draw_sparkles(self, fb):
        """Advance every sparkle and add it (saturating) on top of fb (kernel)."""
        SPARKLE(self.sp_par, (self.sp, SIN_LUT_Q8, fb))


def add_px(fb, o, r, g, b):
    v = fb[o] + r
    fb[o] = 255 if v > 255 else v
    v = fb[o + 1] + g
    fb[o + 1] = 255 if v > 255 else v
    v = fb[o + 2] + b
    fb[o + 2] = 255 if v > 255 else v


# =============================================================================
# Scene
# =============================================================================
async def run(ctx):
    ctx.set_brightness(ctx.param("brightness", BRIGHTNESS))
    ctx.set_gamma(ctx.param("gamma", GAMMA))
    ctx.out.hue_guard = True  # faint colored tails keep their hue instead of greying out
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb
    cv = Canvas(cols, rows)
    sens = float(ctx.param("sens", 1.0))
    sens_x = SENS * (cols / 11.0) * sens
    sens_y = SENS * (rows / 16.0) * sens
    pal_idx = palette_index(ctx.param("palette", 0))
    high_res = cv.high_res
    rand = random.random
    uniform = random.uniform
    sin_lut = SIN_LUT_Q8

    net = lumitron_net.Net()
    if ctx.coordinated:
        wifi_ok = net.is_connected()  # the coordinator owns WiFi (and keeps reconnecting)
    else:
        wifi_ok = await net.connect(ctx)

    receiver = lumitron_mouse.MouseReceiver(ctx.param("port", UDP_PORT))
    try:
        cx = (cols - 1) * 0.5
        cy = (rows - 1) * 0.5
        max_x = float(cols - 1)
        max_y = float(rows - 1)
        hue_f = 0.0
        last_active = ctx.now_ms()
        cursor_on = True  # cleared once faded, so ticks wraparound can never re-light it
        sparkle_accum = 0.0
        tick = 0
        decay = int(ctx.param("decay", TRAIL_DECAY_Q8))
        par = array("i", [cv.n, 0 if decay < 0 else (255 if decay > 255 else decay)])
        bufs = (cv.tr, cv.tg, cv.tb, fb)
        offline_ms = int(ctx.param("offline_ms", OFFLINE_MS))
        last_pkt = last_active  # a panel nobody talks to starts bouncing after offline_ms
        offline = False
        bvx = BOUNCE_VX * (cols / 11.0) * (1.0 if rand() < 0.5 else -1.0)
        bvy = BOUNCE_VY * (rows / 16.0) * (1.0 if rand() < 0.5 else -1.0)
        err_o = ((rows - 1) * cols + cols - 1) * 3  # top-right pixel

        while True:
            now = ctx.now_ms()
            tick = (tick + 1) & 0xFFFF

            # 1. Drain all pending mouse datagrams (also answers BPING)
            dx, dy, wheel, _buttons, clicks, npkt = receiver.poll()
            if npkt:
                last_pkt = now
                if offline:  # the PC is back: it takes over from the current bounce position
                    offline = False
                    last_active = now
                    cursor_on = True
            elif not offline and offline_ms > 0 and ticks_diff(now, last_pkt) >= offline_ms:
                offline = True

            if wheel:
                hue_f = (hue_f + wheel * 4.0) % 64.0
                last_active = now
                cursor_on = True
            if clicks & lumitron_mouse.BTN_RIGHT:
                pal_idx = (pal_idx + 1) % len(PALETTES)
                last_active = now
                cursor_on = True
            if clicks & lumitron_mouse.BTN_MIDDLE:
                cv.clear()
                last_active = now
                cursor_on = True

            pal_name, pal, glint_rgb = PALETTES[pal_idx]
            pr, pg, pb = pal

            if clicks & lumitron_mouse.BTN_RIGHT:
                ci = int(hue_f) & 63
                cv.splat(cx, cy, pr[ci], pg[ci], pb[ci], 0.9)

            # 2. Relative motion (or the offline bounce) -> virtual cursor, continuous trail + stardust wake
            moving = False
            if offline:
                last_active = now
                cursor_on = True
                moving = True
                ox = cx
                oy = cy
                cx += bvx
                cy += bvy
                hx_ = 0
                hy_ = 0
                if cx < 0.0:
                    cx = -cx
                    bvx = -bvx
                    hx_ = 1
                elif cx > max_x:
                    cx = 2.0 * max_x - cx
                    bvx = -bvx
                    hx_ = -1
                if cy < 0.0:
                    cy = -cy
                    bvy = -bvy
                    hy_ = 1
                elif cy > max_y:
                    cy = 2.0 * max_y - cy
                    bvy = -bvy
                    hy_ = -1
                cx = 0.0 if cx < 0.0 else (max_x if cx > max_x else cx)  # tiny panels / huge speeds
                cy = 0.0 if cy < 0.0 else (max_y if cy > max_y else cy)
                if hx_ or hy_:
                    cv.edge_sparks(cx, cy, hx_, hy_, pal, glint_rgb, hue_f)
            elif dx or dy:
                last_active = now
                cursor_on = True
                moving = True
                ox = cx
                oy = cy
                cx += dx * sens_x
                cy -= dy * sens_y  # evdev +Y is down, panel +Y is up
                cx = 0.0 if cx < 0.0 else (max_x if cx > max_x else cx)
                cy = 0.0 if cy < 0.0 else (max_y if cy > max_y else cy)
            if moving:
                sdx = cx - ox
                sdy = cy - oy
                dist = math.sqrt(sdx * sdx + sdy * sdy)

                if dist > 0.001:
                    steps = int(dist * 1.6) + 1
                    if steps > 14:
                        steps = 14
                    inv = 1.0 / steps
                    strength = 0.65 if dist < 1.5 else (0.80 / (1.0 + dist * 0.06))
                    for i in range(1, steps + 1):
                        t = i * inv
                        hue_f = (hue_f + dist * inv * 0.9) % 64.0
                        ci = int(hue_f) & 63
                        cv.splat(ox + sdx * t, oy + sdy * t, pr[ci], pg[ci], pb[ci], strength)

                    sparkle_accum += dist * (1.25 if high_res else 0.95)
                    max_spawn = 5 if high_res else 3
                    spawned = 0
                    gr, gg, gb = glint_rgb
                    while sparkle_accum >= 0.80 and spawned < max_spawn:
                        sparkle_accum -= 0.80
                        spawned += 1
                        u = rand()
                        sx = ox + sdx * u + uniform(-0.45, 0.45)
                        sy = oy + sdy * u + uniform(-0.45, 0.45)
                        svx = sdx * 0.03 + uniform(-0.045, 0.045)
                        svy = sdy * 0.03 + uniform(-0.035, 0.055)
                        if rand() < 0.45:
                            cv.spawn(sx, sy, svx, svy, gr, gg, gb, 38, 88, 1)
                        else:
                            ci = int((hue_f + uniform(-5.0, 5.0)) % 64.0) & 63
                            cv.spawn(sx, sy, svx, svy, pr[ci], pg[ci], pb[ci], 38, 88, 0)
                    if sparkle_accum > 4.0:
                        sparkle_accum = 4.0  # fast flicks: don't bank a backlog of sparkles
                else:
                    ci = int(hue_f) & 63
                    cv.splat(cx, cy, pr[ci], pg[ci], pb[ci], 0.35)  # pushing against an edge

            if clicks & lumitron_mouse.BTN_LEFT:
                last_active = now
                cursor_on = True
                cv.burst(cx, cy, pal, glint_rgb, hue_f)

            hue_f = (hue_f + 0.08) % 64.0  # gentle ambient hue drift

            # 3. Decay the trail and seed ctx.fb from it (kernel), then sparkles on top
            DECAY(par, bufs)
            cv.draw_sparkles(fb)
            hl = cv.draw_hdr(fb)
            if hl:
                ctx.out.hdr = hl  # raised above the LUT peak by present(), within the budget

            # 4. Cursor head: bright pearl-tinted beacon that fades out when idle
            idle = ticks_diff(now, last_active) if cursor_on else CURSOR_IDLE_FADE_MS
            if idle < 0 or idle >= CURSOR_IDLE_FADE_MS:
                cursor_on = False
            else:
                pulse = 0.82 + 0.18 * (sin_lut[(tick * 5) & 255] * 0.00390625)
                k = (1.0 - idle / float(CURSOR_IDLE_FADE_MS)) * pulse
                ci = int(hue_f) & 63
                gr, gg, gb = glint_rgb
                hx = int(cx + 0.5)
                hy = int(cy + 0.5)
                add_px(fb, (hy * cols + hx) * 3,
                       int((pr[ci] * 0.45 + gr * 0.55) * k),
                       int((pg[ci] * 0.45 + gg * 0.55) * k),
                       int((pb[ci] * 0.45 + gb * 0.55) * k))

            # 5. Red top-right dot while WiFi is down (re-checked: the coordinator reconnects)
            if tick % WIFI_RECHECK_FRAMES == 0:
                wifi_ok = net.is_connected()
            if not wifi_ok:
                fb[err_o] = 255
                fb[err_o + 1] = 0
                fb[err_o + 2] = 0

            if not IS_MICROPYTHON:  # desktop status line only (the board ignores it)
                ctx.status("UDP :%d (%s) | pos %.2f,%.2f%s | %s | %s kernel | pkts %d"
                           % (receiver.port, net.ip or "127.0.0.1", cx, cy, " OFFLINE" if offline else "",
                              pal_name, KERNEL_NAME,
                              receiver.packets_received))
            await ctx.present()
    finally:
        receiver.close()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
