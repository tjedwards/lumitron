"""
Lumitron -- Wall Torch on a Stone Dungeon Wall
demo_torch.py: animated pixel-art torch with a living flame, curling smoke and
flickering torchlight raking across bevelled stone bricks.

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python).

Visual Effect:
  - A wooden torch with a brass band and pitch-soaked head is mounted on a wall
    of slate-blue stone bricks with deep navy mortar.
  - The flame is procedural: a teardrop heat profile carved by two octaves of
    upward-scrolling turbulence (smoothly interpolated, so it moves in sub-pixel
    steps), leaning with slow drafts and licking off small tongues at the tip.
  - The hottest core and occasional rising embers are driven HDR-bright, above
    the normal white peak, under their own current budget.
  - Smoke leaves the tip as a soft ribbon that curls through a slowly travelling
    draft field and fades as it widens toward the top.
  - Torchlight is real lighting, not a tint: every brick pixel has a bevel normal,
    and the wall is lit by a point light in front of it. As the flame sways the
    highlights slide along the brick edges, and the flicker breathes near the torch
    while the far wall stays steady.

Performance design (pure bytecode on ESP32-S3, see README "Panel Rendering Notes"):
  - All lighting is precomputed once into a few column-major frames:
      ambient frame (cool ambient + steady warm bounce + glowing embers in the torch
      head) and LIGHT_POSITIONS torch-light frames, one per light x position.
  - Output is additive in linear PWM:  out = lut_a[amb] + lut_b[lit_k] + lut_c[lit_k+1].
    Flicker intensity and the sub-position blend between the two nearest light
    frames are folded into the two light LUTs (cached by quantized scale), so the
    per-frame cost is 3 slice copies + one 3-table LUT pass over the torch-lit pixels
    + the flame/smoke region. Frames are stored lit-pixels-first; the far wall (where the
    torch can never add a PWM step) is only rewritten where an overlay touched it or when
    the ambient LUT changes (ACL).
  - Overlays (flame, smoke, embers) blend into the ambient slot and attenuate the
    light slots underneath (in encoded space, exactly), so smoke and flame occlude
    the lit wall correctly.
  - Automatic Current Limiter enforced before np.write() (re-flushed on the same
    frame), HDR added afterwards within the remaining headroom.

Dual Runtime Support:
  - Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
  - Runs on desktop Python with an LED-accurate ANSI truecolor terminal preview.
"""

import gc
import math
import os
import random
import sys
import time

try:
    from array import array
except ImportError:  # pragma: no cover
    from uarray import array

# =============================================================================
# Matrix & Hardware Configuration (Loaded via devices.py)
# =============================================================================
import devices

CFG = devices.get_device_config()
IDX_FLAT = devices.build_index_table(CFG)

PIN_NUM = CFG["pin"]
NUM_COLS = CFG["cols"]
NUM_ROWS = CFG["rows"]
NUM_LEDS = CFG["num_leds"]
NUM_PIXELS = NUM_COLS * NUM_ROWS

COLS = NUM_COLS
ROWS = NUM_ROWS
CB = ROWS * 3                    # Bytes per frame column (column-major RGB)
FB_BYTES = COLS * CB
SX = COLS / 21.0                 # Horizontal size scale vs. 21x32 reference
SY = ROWS / 32.0                 # Vertical size scale vs. 21x32 reference

BRIGHTNESS = 0.30                # Peak PWM fraction for source white (255) after the LED curve
FRAME_DELAY_MS = 40              # ~25 FPS (np.write of 651-693 LEDs alone is ~20 ms)

# LED tone curve (same as lumitron_parallax / demo_tapestry): palettes are sRGB,
# WS2812 PWM is linear light.  out = peak * ((v - BLACK_POINT) / (255 - BLACK_POINT)) ** LED_GAMMA
LED_GAMMA = 2.2
BLACK_POINT = 8
SHADOW_LIFT_MIN = 24             # Wall channels >= this never round down to an off LED (baked)
HUE_GUARD_RATIO = 0.6            # ...unless they are a dark pixel's weak channel (keeps hue)

# =============================================================================
# HDR & Power Budget (Molex +5V rail)
# =============================================================================
HDR_MODE = True                  # Flame core + embers above the SDR white peak
HDR_PEAK = 235                   # PWM level the hottest core channel can reach (0-255)
HDR_BUDGET_MA = 550              # Max extra current HDR pixels may add (also capped by ACL headroom)
HDR_HEAT = 0.68                  # Flame heat (0..1) above which core pixels go HDR
MAX_CURRENT_MA = 2500
LED_CHANNEL_MAX_MA = 20.0
LED_QUIESCENT_MA = 0.6

if hasattr(os, "environ"):
    _env_hdr = os.environ.get("LUMITRON_HDR")
    if _env_hdr is not None:
        HDR_MODE = _env_hdr.strip().lower() not in ("0", "false", "no", "off")
    _env_ma = os.environ.get("LUMITRON_MAX_MA")
    if _env_ma is not None:
        try:
            MAX_CURRENT_MA = max(500, int(_env_ma))
        except ValueError:
            pass

ACTIVE_BUDGET_MA = max(200.0, MAX_CURRENT_MA - NUM_LEDS * LED_QUIESCENT_MA)
MA_PER_LEVEL = LED_CHANNEL_MAX_MA / 255.0
REPORT_S = 30.0                  # On MicroPython: print FPS / per-frame CPU ms / heap this often (0 = off)

# =============================================================================
# Scene Tuning (sizes in 21x32 reference pixels, scaled to the active panel)
# =============================================================================
# Wall & materials (sRGB). Saturation is deliberately richer than the muted
# reference art: slate-blue stone, navy mortar, cool ambient vs warm torchlight.
STONE_RGB = (96, 100, 108)
MORTAR_RGB = (34, 44, 74)
WOOD_RGB = (132, 80, 46)
BRASS_RGB = (214, 158, 88)
HEAD_RGB = (118, 56, 38)
IRON_RGB = (50, 52, 64)
LIP_RGB = (170, 96, 58)

AMBIENT_RGB = (0.28, 0.54, 1.00)  # Cool dungeon ambient (linear light)
AMBIENT_K = 0.58                 # Ambient strength at the bottom of the wall. Perceived far-wall
                                 # brightness on the panel: 0.85 -> 100%, 0.72 -> 85%, 0.58 -> 73%
AMBIENT_TOP = 0.72               # Fraction of ambient lost toward the top (darker vault)
BOUNCE_RGB = (1.00, 0.62, 0.36)  # Steady warm fill bounced around the room (does not flicker)
BOUNCE_K = 0.14
BOUNCE_R = 9.0                   # Reference px
LIGHT_RGB = (1.00, 0.56, 0.24)   # Direct torchlight (flickers)
LIGHT_GAIN = 9.0
LIGHT_Z = 2.6                    # Light distance in front of the wall (reference px)
LIGHT_R = 7.0                    # Distance falloff radius (reference px)
LIGHT_POSITIONS = 7              # Precomputed light x positions (interpolated live)
LIGHT_SWAY = 1.7                 # +/- light-centre travel across those frames (reference px)

# Flame
FLAME_H = 14.4                   # Body height (reference px) at intensity 1.0
FLAME_CORE_VAR = 0.11            # Heat pulses rising through the core (0 = steady core)
FLAME_W = 4.1                    # Half-width at the widest point (reference px)
FLAME_LEAN = 2.2                 # Tip displacement at full draft lean (reference px)
FLAME_RISE = 7.5                 # Turbulence scroll speed (reference px / s)
FLAME_NOISE = 0.62               # How strongly turbulence carves the body (more at the tip)
TONGUE_RATE = 5.0                # Detached flame licks per second
EMBER_RATE = 0.55                # Rising sparks per second
MAX_EMBERS = 4

# Smoke
SMOKE_EMIT_S = 0.15              # Seconds between smoke puffs (~0.5 rows apart: still continuous)
SMOKE_DENSITY = 560.0            # Density a fresh puff splats (bilinear, capped at 255 per pixel)
SMOKE_RISE = 3.3                 # Reference px / s
SMOKE_ALPHA = 0.72               # Peak opacity of a dense ribbon
SMOKE_WARM = (196, 124, 72)      # Smoke just above the flame (lit from below)
SMOKE_COOL = (122, 102, 112)       # Smoke near the top of the wall
DRAFT_AMP = 2.3                  # Curl strength of the draft field (reference px / s)

# =============================================================================
# Dual Runtime: MicroPython Hardware vs Desktop ANSI Terminal Simulator
# =============================================================================
try:
    import machine
    import neopixel
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False


class MockNeoPixel:
    """Real-time ANSI truecolor terminal simulator matching MicroPython NeoPixel.buf layout."""
    ORDER = (1, 0, 2, 3)         # Same GRB byte order as WS2812 on MicroPython

    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.bpp = 3
        self.buf = bytearray(num_leds * 3)
        self.last_render_time = 0.0
        self.status_line = ""
        self.started = False
        self.disp_lut = None

    def __setitem__(self, index, val):
        o = index * 3
        self.buf[o + 1] = val[0]
        self.buf[o] = val[1]
        self.buf[o + 2] = val[2]

    def set_status(self, status):
        self.status_line = status

    def write(self):
        if not self.started:
            sys.stdout.write("\033[?25l\033[2J\033[H")
            self.started = True
        now = time.time()
        if now - self.last_render_time < 0.030:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON: WALL TORCH (%s: %dx%d) ===\033[K\n"
            % (CFG["profile"], NUM_COLS, NUM_ROWS),
            "%s\033[K\n" % self.status_line,
            "       +" + "--" * NUM_COLS + "+\033[K\n",
        ]
        # Emulate how linear LED light looks to the eye (re-encode to sRGB); HDR clips at white
        dl = self.disp_lut
        if dl is None:
            peak = max(1.0, 255.0 * BRIGHTNESS)
            dl = self.disp_lut = [min(255, int(255.0 * (v / peak) ** (1.0 / 2.2) + 0.5))
                                  for v in range(256)]
        buf = self.buf
        for row in range(NUM_ROWS - 1, -1, -1):
            row_str = ["%2d     |" % row]
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                bo = IDX_FLAT[row_off + col] * 3
                g, r, b = buf[bo], buf[bo + 1], buf[bo + 2]
                if r == 0 and g == 0 and b == 0:
                    row_str.append("  ")
                else:
                    row_str.append("\033[38;2;%d;%d;%dm██" % (dl[r], dl[g], dl[b]))
            row_str.append("\033[0m|\033[K\n")
            lines.append("".join(row_str))
        lines.append("       +" + "--" * NUM_COLS + "+\033[K\n")
        lines.append("Press Ctrl+C to exit.\033[K\n")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()


if IS_MICROPYTHON:
    pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(pin, NUM_LEDS)
else:
    pin = None
    np = MockNeoPixel(None, NUM_LEDS)

NP_BUF = np.buf
R_OFF = np.ORDER[0]
G_OFF = np.ORDER[1]
B_OFF = np.ORDER[2]

# Byte offset into np.buf for each column-major frame pixel p = x * ROWS + y
IDX_BUF = array("H", [IDX_FLAT[y * COLS + x] * 3 for x in range(COLS) for y in range(ROWS)])


def sleep_ms(ms):
    if IS_MICROPYTHON:
        time.sleep_ms(ms)
    else:
        time.sleep(ms / 1000.0)


def ticks_ms():
    if IS_MICROPYTHON:
        return time.ticks_ms()
    return int(time.time() * 1000.0)


def ticks_us():
    if IS_MICROPYTHON:
        return time.ticks_us()
    return int(time.time() * 1000000.0)


def ticks_diff(t1, t0):
    if IS_MICROPYTHON:
        return time.ticks_diff(t1, t0)
    return t1 - t0


def clear_strip():
    for i in range(len(NP_BUF)):
        NP_BUF[i] = 0
    np.write()


# =============================================================================
# Output: three additive slots through cached brightness LUTs
# =============================================================================
_INV_RANGE = 1.0 / (255 - BLACK_POINT)
_BASE = [0.0 if v <= BLACK_POINT else 255.0 * ((v - BLACK_POINT) * _INV_RANGE) ** LED_GAMMA
         for v in range(256)]
LUT_Q = 256                      # LUT scale quantization (steps per full-scale 1.0)
_LUTS = {}


def lut_for(q):
    """Cached sRGB -> PWM LUT at scale q / LUT_Q (of full 255 output)."""
    t = _LUTS.get(q)
    if t is None:
        if len(_LUTS) >= 160:
            _LUTS.clear()
        t = bytearray(256)
        s = q / LUT_Q
        base = _BASE
        for v in range(256):
            o = int(base[v] * s + 0.5)
            t[v] = 255 if o > 255 else o
        _LUTS[q] = t
    return t


def flush_near(fa, fl, fm, la, lb, lc, idx):
    """np.buf = la[fa] + lb[fl] + lc[fm] (linear PWM sum) for the torch-lit pixels.

    Frames are stored lit-pixels-first, so this walks a contiguous prefix (idx = their
    np.buf offsets). Callers keep the three LUT scales summing below 1.0 (no clamp needed).
    Returns the summed output levels.
    """
    nb = NP_BUF
    total = 0
    s = 0
    if R_OFF == 1 and G_OFF == 0 and B_OFF == 2:
        for o in idx:
            r = la[fa[s]] + lb[fl[s]] + lc[fm[s]]
            g = la[fa[s + 1]] + lb[fl[s + 1]] + lc[fm[s + 1]]
            b = la[fa[s + 2]] + lb[fl[s + 2]] + lc[fm[s + 2]]
            nb[o] = g
            nb[o + 1] = r
            nb[o + 2] = b
            total += r + g + b
            s += 3
    else:
        ro = R_OFF
        go = G_OFF
        bo = B_OFF
        for o in idx:
            r = la[fa[s]] + lb[fl[s]] + lc[fm[s]]
            g = la[fa[s + 1]] + lb[fl[s + 1]] + lc[fm[s + 1]]
            b = la[fa[s + 2]] + lb[fl[s + 2]] + lc[fm[s + 2]]
            nb[o + ro] = r
            nb[o + go] = g
            nb[o + bo] = b
            total += r + g + b
            s += 3
    return total


def flush_far(fa, amb, la, offs, idxf):
    """Write far (unlit) pixels at frame byte offsets `offs` through the ambient LUT only.

    Returns sum(output) - sum(ambient-only output) over them, i.e. what the overlays
    on these pixels add to (or take from) the static far-wall current.
    """
    nb = NP_BUF
    ro = R_OFF
    go = G_OFF
    bo = B_OFF
    d = 0
    for s in offs:
        o = idxf[s // 3]
        r = la[fa[s]]
        g = la[fa[s + 1]]
        b = la[fa[s + 2]]
        nb[o + ro] = r
        nb[o + go] = g
        nb[o + bo] = b
        d += r + g + b - la[amb[s]] - la[amb[s + 1]] - la[amb[s + 2]]
    return d


def flush_far_all(fa, amb, la, start, idxf):
    """Write every far pixel (after the ambient LUT changed). Returns the static far-wall sum."""
    nb = NP_BUF
    ro = R_OFF
    go = G_OFF
    bo = B_OFF
    base = 0
    s = start
    for j in range(start // 3, len(idxf)):
        o = idxf[j]
        nb[o + ro] = la[fa[s]]
        nb[o + go] = la[fa[s + 1]]
        nb[o + bo] = la[fa[s + 2]]
        base += la[amb[s]] + la[amb[s + 1]] + la[amb[s + 2]]
        s += 3
    return base


def apply_hdr(lst, headroom_ma, acl):
    """Raise HDR pixels in np.buf above the LUT peak (max with what's there).

    lst: [(p, r, g, b)] in PWM levels, dimmed with the ACL. Scaled down as a group to fit
    HDR_BUDGET_MA and the remaining ACL headroom. Returns the extra output levels added.
    """
    want = 0
    for _, r, g, b in lst:
        want += r + g + b
    want *= acl
    if want <= 0:
        return 0
    cap = min(HDR_BUDGET_MA, headroom_ma) / MA_PER_LEVEL
    if cap <= 0:
        return 0
    k = acl if want <= cap else acl * cap / want
    nb = NP_BUF
    idxb = IDX_BUF
    ro = R_OFF
    go = G_OFF
    bo = B_OFF
    added = 0
    for p, r, g, b in lst:
        o = idxb[p]
        for off, v in ((ro, r), (go, g), (bo, b)):
            v = int(v * k)
            if v > 255:
                v = 255
            old = nb[o + off]
            if v > old:
                nb[o + off] = v
                added += v - old
    return added


# =============================================================================
# Encoding helpers (linear light <-> stored sRGB-like bytes)
# =============================================================================
_ENC_INV_G = 1.0 / LED_GAMMA


def enc(lin):
    """Linear light (1.0 = slot peak) -> stored byte such that _BASE[byte] / 255 ~= lin."""
    if lin <= 0.0:
        return 0
    v = int(BLACK_POINT + (255 - BLACK_POINT) * lin ** _ENC_INV_G + 0.5)
    return 255 if v > 255 else v


def srgb_lin(c):
    return ((c[0] / 255.0) ** 2.2, (c[1] / 255.0) ** 2.2, (c[2] / 255.0) ** 2.2)


# Attenuation of an encoded light-slot byte by (1 - alpha): v' = BP + (v - BP) * (1 - a)^(1/gamma)
# Indexed by alpha >> 4 (alpha in 0..256).
ATT = bytearray(17)
for _i in range(17):
    ATT[_i] = int(255 * (1.0 - _i / 16.0) ** _ENC_INV_G + 0.5)


def bake_lift(data):
    """Bake the shadow lift into the static ambient frame (instead of the LUT).

    A channel >= SHADOW_LIFT_MIN that would round to an off LED is raised to the first byte
    that lights 1 PWM step, so dark stone keeps its detail -- unless it is a dark pixel's weak
    channel (< HUE_GUARD_RATIO x its strongest in linear light), which would shift dark hues
    toward grey/purple. Conversely, a very dark pixel's weak channel that would only round *up*
    to 1 step (e.g. slate (0.45, 0.69, 1.25) -> teal (0, 1, 1)) is rounded down instead. Done once at build time, so smoke and flame blended over the wall are
    never lifted (lifting those per frame lit stray cyan/grey specks at the smoke's edges).
    """
    base = _BASE
    br = BRIGHTNESS
    first = BLACK_POINT + 1
    while first < 255 and base[first] * br < 0.5:
        first += 1
    lo = SHADOW_LIFT_MIN
    ratio = HUE_GUARD_RATIO
    for o in range(0, len(data), 3):
        r = data[o]
        g = data[o + 1]
        b = data[o + 2]
        m = base[max(r, g, b)]
        lim = m * ratio
        dark = m * br < 2.5
        for j, v in ((o, r), (o + 1, g), (o + 2, b)):
            if base[v] >= lim:
                if lo <= v < first:
                    data[j] = first
            elif dark and v >= first and base[v] * br < 1.0:
                data[j] = first - 1             # weak channel would round up to match: navy, not teal
    return data


def _flame_lut():
    """64-entry heat -> (r, g, b, alpha 0..256) ramp: deep red -> orange -> amber -> yellow -> pale gold."""
    stops = (
        (0.00, (150, 22, 4)),
        (0.14, (214, 52, 6)),
        (0.32, (246, 104, 12)),
        (0.52, (255, 156, 26)),
        (0.72, (255, 210, 64)),
        (0.90, (255, 238, 150)),
        (1.00, (255, 248, 196)),
    )
    out = []
    for i in range(64):
        h = i / 63.0
        for j in range(len(stops) - 1):
            h0, c0 = stops[j]
            h1, c1 = stops[j + 1]
            if h <= h1:
                t = (h - h0) / (h1 - h0)
                c = (int(c0[0] + (c1[0] - c0[0]) * t + 0.5),
                     int(c0[1] + (c1[1] - c0[1]) * t + 0.5),
                     int(c0[2] + (c1[2] - c0[2]) * t + 0.5))
                break
        a = 256 if h >= 0.12 else int(40 + 216 * h / 0.12)
        out.append((c[0], c[1], c[2], a))
    return out


FLAME_LUT = _flame_lut()


def _noise_tex(seed_scale):
    """16 x 64 tileable smooth value noise (bytes, 0..255), two octaves."""
    W = 16
    H = 64
    out = bytearray(W * H)
    acc = [0.0] * (W * H)
    for cell, amp in ((4, 0.65), (2, 0.35)):
        gw = W // cell
        gh = H // cell
        grid = [random.random() for _ in range(gw * gh)]
        for y in range(H):
            gy = y / cell
            y0 = int(gy)
            fy = gy - y0
            fy = fy * fy * (3.0 - 2.0 * fy)
            y0 %= gh
            y1 = (y0 + 1) % gh
            for x in range(W):
                gx = x / cell
                x0 = int(gx)
                fx = gx - x0
                fx = fx * fx * (3.0 - 2.0 * fx)
                x0 %= gw
                x1 = (x0 + 1) % gw
                a = grid[y0 * gw + x0] + (grid[y0 * gw + x1] - grid[y0 * gw + x0]) * fx
                b = grid[y1 * gw + x0] + (grid[y1 * gw + x1] - grid[y1 * gw + x0]) * fx
                acc[y * W + x] += amp * (a + (b - a) * fy)
    lo = min(acc)
    hi = max(acc)
    k = 255.0 / max(1e-6, hi - lo)
    for i in range(W * H):
        out[i] = int((acc[i] - lo) * k)
    return bytes(out)


# =============================================================================
# Static scene: wall + torch, prelit into ambient and torch-light frames
# =============================================================================
def _ry(v):
    r = int(v * SY + 0.5)
    return r if r > 1 else 1


def build_static():
    """Returns (amb_frame, [lit_frame_k], geometry dict). Floats are transient (per pixel)."""
    cx = COLS // 2
    hw = 1                                       # wood half-width (3 px)
    handle_h = max(2, _ry(3))
    band_y = handle_h
    head_y0 = band_y + 1
    head_h = max(1, _ry(4))
    lip_y = head_y0 + head_h
    flame_y0 = lip_y + 0.55                      # flame base (float rows)
    light_y = flame_y0 + 0.36 * FLAME_H * SY     # light centre (rows)

    # Brick courses: each course is a list of mortar column boundaries
    bh = max(3, int(6 * SY + 0.5))               # course height incl. 1 mortar row
    bw = max(4, int(9 * SX + 0.5))               # nominal brick width incl. mortar
    courses = []
    n_courses = ROWS // bh + 2
    for c in range(n_courses):
        x = -random.randint(1, bw - 1) if c % 2 else -random.randint(bw // 2, bw - 1)
        bounds = []
        tints = []
        while x < COLS + bw:
            bounds.append(x)
            w = random.randint(-4, 4)                # slight warm / cool cast per stone
            tints.append((random.uniform(0.84, 1.12), w, 0, -w))
            x += random.randint(max(3, bw - 2), bw + 2)
        bounds.append(x)
        courses.append((bounds, tints))
    y_off = random.randint(0, bh - 1)

    light_xs = []
    for k in range(LIGHT_POSITIONS):
        f = k / (LIGHT_POSITIONS - 1) * 2.0 - 1.0
        light_xs.append(cx + f * LIGHT_SWAY * SX)

    amb = bytearray(FB_BYTES)
    lits = [bytearray(FB_BYTES) for _ in range(LIGHT_POSITIONS)]
    stone = STONE_RGB
    lr2 = LIGHT_R * LIGHT_R
    lz = LIGHT_Z
    for x in range(COLS):
        for y in range(ROWS):
            # ---- material -------------------------------------------------
            nx = 0.0
            ny = 0.0
            ao = 1.0
            emis = None
            spec = 0.0
            dx = x - cx
            if y < handle_h and -hw <= dx <= hw:
                g = 1.0 + 0.10 * ((y * 7 + x * 3) % 3 - 1)
                base = (WOOD_RGB[0] * g, WOOD_RGB[1] * g, WOOD_RGB[2] * g)
                nx = 0.75 * dx
                ny = 0.15
            elif y == band_y and -hw <= dx <= hw:
                base = BRASS_RGB
                nx = 0.7 * dx
                ny = 0.55
                spec = 1.0
            elif head_y0 <= y < lip_y and -hw <= dx <= hw:
                base = HEAD_RGB
                nx = 0.6 * dx
                ny = 0.25
                if y == lip_y - 1:
                    emis = (0.10, 0.025, 0.004)  # pitch smouldering under the flame
            elif head_y0 <= y < lip_y and (dx == -hw - 1 or dx == hw + 1):
                base = IRON_RGB
                nx = 0.8 if dx > 0 else -0.8
            elif y == lip_y and -hw - 1 <= dx <= hw + 1:
                base = LIP_RGB
                ny = 1.4
                nx = 0.5 * dx / (hw + 1)
                emis = (0.16, 0.045, 0.006) if -hw <= dx <= hw else None
            else:
                # ---- stone wall ---------------------------------------------
                yy = y + y_off
                c = yy // bh
                v = yy - c * bh
                bounds, tints = courses[c]
                bi = 0
                while bounds[bi + 1] <= x:
                    bi += 1
                left = bounds[bi]
                right = bounds[bi + 1]
                if v == bh - 1 or x == left:
                    base = MORTAR_RGB
                    ao = 0.70
                else:
                    tk, tr, tg, tb = tints[bi]
                    n = random.uniform(0.92, 1.08)
                    if random.random() < 0.04:
                        n *= 0.62                 # chips / pits
                    k = tk * n
                    base = (stone[0] * k + tr, stone[1] * k + tg, stone[2] * k + tb)
                    dyb = v
                    dyt = bh - 2 - v
                    dxl = x - left - 1
                    dxr = right - 1 - x
                    if dyt == 0:
                        ny += 0.55
                    elif dyb == 0:
                        ny -= 0.45
                    if dxl == 0:
                        nx -= 0.45
                    elif dxr == 0:
                        nx += 0.45
                    if (dyt == 0 or dyb == 0) and (dxl == 0 or dxr == 0):
                        base = (base[0] * 0.82, base[1] * 0.82, base[2] * 0.82)
                    nx += random.uniform(-0.14, 0.14)
                    ny += random.uniform(-0.14, 0.14)
            nz = 1.0
            nl = math.sqrt(nx * nx + ny * ny + nz * nz)
            nx /= nl
            ny /= nl
            nz /= nl
            ar, ag, ab = srgb_lin((max(0, min(255, base[0])), max(0, min(255, base[1])),
                                   max(0, min(255, base[2]))))

            # ---- ambient frame (cool ambient + steady warm bounce + embers) ----
            dxr_ = dx / SX
            dyr_ = (y - light_y) / SY
            d2 = dxr_ * dxr_ + dyr_ * dyr_
            amb_k = AMBIENT_K * (1.0 - AMBIENT_TOP * y / ROWS) * ao
            bnc = BOUNCE_K / (1.0 + d2 / (BOUNCE_R * BOUNCE_R)) * ao
            lr = ar * (AMBIENT_RGB[0] * amb_k + BOUNCE_RGB[0] * bnc)
            lg = ag * (AMBIENT_RGB[1] * amb_k + BOUNCE_RGB[1] * bnc)
            lb = ab * (AMBIENT_RGB[2] * amb_k + BOUNCE_RGB[2] * bnc)
            if emis is not None:
                lr += emis[0]
                lg += emis[1]
                lb += emis[2]
            o = (x * ROWS + y) * 3
            amb[o] = enc(lr)
            amb[o + 1] = enc(lg)
            amb[o + 2] = enc(lb)

            # ---- torch-light frames: lambert on the bevel normal, soft distance falloff ----
            ly_ = (light_y - y) / SY
            for k in range(LIGHT_POSITIONS):
                lx_ = (light_xs[k] - x) / SX
                r2 = lx_ * lx_ + ly_ * ly_ + lz * lz
                rinv = 1.0 / math.sqrt(r2)
                ndl = (nx * lx_ + ny * ly_ + nz * lz) * rinv
                if ndl <= 0.0:
                    continue
                fall = 1.0 / (1.0 + r2 / lr2)
                e = LIGHT_GAIN * ndl * fall * fall * (0.55 + 0.45 * ao)
                if spec:
                    e *= 1.0 + 1.6 * ndl ** 6    # brass catches a glossy highlight
                fr = lits[k]
                fr[o] = enc(ar * LIGHT_RGB[0] * e)
                fr[o + 1] = enc(ag * LIGHT_RGB[1] * e)
                fr[o + 2] = enc(ab * LIGHT_RGB[2] * e)
    # Drop torch light that can never reach 1 PWM step (even at peak flicker): those pixels
    # become "far" and skip the three-slot flush entirely.
    cut = BLACK_POINT + 1
    while cut < 255 and _BASE[cut] * BRIGHTNESS * 1.25 < 0.5:
        cut += 1
    for fr in lits:
        for i in range(FB_BYTES):
            if fr[i] < cut:
                fr[i] = 0
    bake_lift(amb)
    geo = {
        "cx": cx,
        "flame_y0": flame_y0,
        "lip_y": lip_y,
    }
    return bytes(amb), [bytes(f) for f in lits], geo


# =============================================================================
# Torch Scene
# =============================================================================
TWO_PI_K = 6283.185307179586     # 2*pi*1000: wrap time so float32 phases stay precise


def _permute(src, order):
    """Reorder a column-major frame into `order` (lit pixels first)."""
    out = bytearray(FB_BYTES)
    for j, p in enumerate(order):
        out[j * 3:j * 3 + 3] = src[p * 3:p * 3 + 3]
    return bytes(out)


class Torch:
    def __init__(self):
        amb, lits, geo = build_static()
        # Reorder frames lit-pixels-first: the three-slot flush then walks a contiguous
        # prefix, and the unlit far wall is only rewritten where overlays touched it.
        near = []
        far = []
        for p in range(NUM_PIXELS):
            o = p * 3
            lit = False
            for fr in lits:
                if fr[o] or fr[o + 1] or fr[o + 2]:
                    lit = True
                    break
            (near if lit else far).append(p)
        order = near + far
        self.foff = array("H", [0] * NUM_PIXELS)    # column-major pixel -> frame byte offset
        for j, p in enumerate(order):
            self.foff[p] = j * 3
        self.idxf = array("H", [IDX_BUF[p] for p in order])   # frame pixel -> np.buf offset
        self.idx_near = array("H", [IDX_BUF[p] for p in near])
        self.near_bytes = len(near) * 3

        self.amb = _permute(amb, order)
        self.lits = [_permute(f, order) for f in lits]
        amb = lits = near = far = order = None
        gc.collect()
        self.fa = bytearray(FB_BYTES)
        self.fl = bytearray(FB_BYTES)
        self.fm = bytearray(FB_BYTES)
        self.dens = bytearray(NUM_PIXELS)
        self.dirty = []                 # far-wall frame offsets overlays wrote this frame
        self.dirty_prev = []
        self.tex = _noise_tex(1.0)
        self.cx = geo["cx"]
        self.fy0 = geo["flame_y0"]
        self.H0 = FLAME_H * SY
        self.W0 = FLAME_W * SX
        self.H = self.H0
        self.t = 0.0
        # Flicker (smoothed random walk) and draft lean
        self.I = 1.0
        self.I_tgt = 1.0
        self.I_timer = 0.0
        self.lean = 0.0
        self.lean_tgt = 0.0
        self.lean_timer = 0.0
        self.scroll1 = 0.0
        self.scroll2 = 0.0
        self.draft_ph = 0.0
        self.wind = 0.0
        self.tip_x = float(self.cx)
        self.tip_y = self.fy0 + self.H0
        self.smoke = []
        self.smoke_acc = 0.0
        self.tongues = []
        self.embers = []
        self.hdr = []
        self.light_pos = (LIGHT_POSITIONS - 1) * 0.5
        self.light_i = 1.0
        # Pre-roll so the smoke ribbon is already established on the first frame
        for _ in range(int(5.0 / 0.04)):
            self.update(0.04)

    # --- simulation ----------------------------------------------------------
    def update(self, dt):
        t = self.t + dt
        if t >= TWO_PI_K:
            t -= TWO_PI_K
        self.t = t

        # Flicker: new random target every 60-180 ms, occasional gutter dips
        self.I_timer -= dt
        if self.I_timer <= 0.0:
            self.I_timer = random.uniform(0.06, 0.18)
            if random.random() < 0.035:
                self.I_tgt = random.uniform(0.72, 0.82)
            else:
                self.I_tgt = 1.0 + (random.random() + random.random() - 1.0) * 0.14
        a = dt * 13.0
        self.I += (self.I_tgt - self.I) * (a if a < 1.0 else 1.0)
        breathe = 0.035 * math.sin(t * 0.73) + 0.02 * math.sin(t * 2.31)
        intensity = self.I + breathe

        # Drafts: lean drifts toward a new target every 0.7-2.4 s
        self.lean_timer -= dt
        if self.lean_timer <= 0.0:
            self.lean_timer = random.uniform(0.7, 2.4)
            self.lean_tgt = random.uniform(-0.85, 0.85)
        a = dt * 1.8
        self.lean += (self.lean_tgt - self.lean) * (a if a < 1.0 else 1.0)
        self.wind = self.lean * 0.55

        self.H = self.H0 * (0.52 + 0.48 * intensity)
        self.scroll1 = (self.scroll1 + dt * FLAME_RISE * SY) % 64.0
        self.scroll2 = (self.scroll2 + dt * FLAME_RISE * 1.7 * SY) % 64.0
        self.draft_ph = (self.draft_ph + dt * 0.55) % 6.283185307179586

        # Light follows the flame body (lean + fast wobble), intensity follows the flicker
        wob = 0.18 * math.sin(t * 8.7) + 0.10 * math.sin(t * 13.1)
        half = (LIGHT_POSITIONS - 1) * 0.5
        lp = half + (self.lean * 0.62 + wob) * half
        self.light_pos = 0.0 if lp < 0.0 else (LIGHT_POSITIONS - 1.0 if lp > LIGHT_POSITIONS - 1.0 else lp)
        self.light_i = intensity

        # Tip of the body (smoke source)
        self.tip_x = self.cx + self.lean * FLAME_LEAN * SX + 0.25 * math.sin(t * 5.9) * SX
        self.tip_y = self.fy0 + self.H * 0.98

        self._update_smoke(dt)
        self._update_tongues(dt)
        self._update_embers(dt)

    def _update_smoke(self, dt):
        self.smoke_acc += dt
        while self.smoke_acc >= SMOKE_EMIT_S:
            self.smoke_acc -= SMOKE_EMIT_S
            life = (ROWS + 2 - self.tip_y) / (SMOKE_RISE * SY) * random.uniform(0.95, 1.25)
            self.smoke.append([self.tip_x + random.uniform(-0.25, 0.25) * SX,
                               self.tip_y + random.uniform(-0.3, 0.3), 0.0, life,
                               random.uniform(0.85, 1.15)])
        ph = self.draft_ph
        ph2 = ph * 1.7
        wind = self.wind * SX
        rise = SMOKE_RISE * SY * dt
        amp = DRAFT_AMP * SX
        inv_sy = 1.0 / SY
        sin = math.sin
        lim = ROWS + 1.5
        alive = []
        for p in self.smoke:
            age = p[2] + dt
            p[2] = age
            if age >= p[3] or p[1] > lim:
                continue
            yr = p[1] * inv_sy
            p[1] += rise * (1.0 - 0.3 * age / p[3])
            ease = age * 1.5
            if ease > 1.0:
                ease = 1.0
            p[0] += (amp * (sin(yr * 0.42 - ph) + 0.45 * sin(yr * 0.93 + ph2)) + wind) * dt * ease
            alive.append(p)
        self.smoke = alive

    def _update_tongues(self, dt):
        if random.random() < TONGUE_RATE * dt:
            side = random.uniform(-1.0, 1.0)
            hh = random.uniform(0.5, 0.95)
            self.tongues.append([self.cx + self.lean * FLAME_LEAN * SX * hh * hh
                                 + side * self.W0 * (1.1 - hh),
                                 self.fy0 + self.H * hh,
                                 random.uniform(6.0, 10.0) * SY,
                                 0.0, random.uniform(0.16, 0.32), random.uniform(0.38, 0.56)])
        alive = []
        for g in self.tongues:
            g[3] += dt
            if g[3] < g[4]:
                g[1] += g[2] * dt
                g[0] += self.wind * 0.8 * SX * dt
                alive.append(g)
        self.tongues = alive

    def _update_embers(self, dt):
        if len(self.embers) < MAX_EMBERS and random.random() < EMBER_RATE * dt:
            self.embers.append([self.tip_x + random.uniform(-0.8, 0.8) * SX,
                                self.fy0 + self.H * random.uniform(0.55, 0.9),
                                random.uniform(-1.2, 1.2) * SX, random.uniform(4.5, 8.0) * SY,
                                0.0, random.uniform(0.8, 1.7), random.uniform(0.0, 6.28)])
        alive = []
        for e in self.embers:
            e[4] += dt
            if e[4] >= e[5]:
                continue
            e[0] += (e[2] + self.wind * SX + 0.9 * math.sin(e[4] * 7.0 + e[6])) * dt
            e[1] += e[3] * dt
            e[3] *= 1.0 - 0.6 * dt
            if -1.0 < e[0] < COLS and e[1] < ROWS:
                alive.append(e)
        self.embers = alive

    # --- rendering -------------------------------------------------------------
    def render(self):
        """Fill fa/fl/fm for this frame; returns (frac, intensity) for the light-slot LUTs."""
        fa = self.fa
        fl = self.fl
        fm = self.fm
        pos = self.light_pos
        k = int(pos)
        if k >= LIGHT_POSITIONS - 1:
            k = LIGHT_POSITIONS - 2
        fa[:] = self.amb
        fl[:] = self.lits[k]
        fm[:] = self.lits[k + 1]
        self.dirty_prev = self.dirty
        self.dirty = []
        self.hdr = []
        self._draw_smoke(fa, fl, fm)
        self._draw_flame(fa, fl, fm)
        self._draw_tongues(fa, fl, fm)
        self._draw_embers(fa, fl, fm)
        return pos - k, self.light_i

    def _cover(self, fa, fl, fm, i, c0, c1, c2, al):
        """Blend colour into the ambient slot and occlude the light slots by alpha (0..256)."""
        if i >= self.near_bytes:
            self.dirty.append(i)
        v = fa[i]
        fa[i] = v + (((c0 - v) * al) >> 8)
        v = fa[i + 1]
        fa[i + 1] = v + (((c1 - v) * al) >> 8)
        v = fa[i + 2]
        fa[i + 2] = v + (((c2 - v) * al) >> 8)
        if al >= 248:
            fl[i] = fl[i + 1] = fl[i + 2] = 0
            fm[i] = fm[i + 1] = fm[i + 2] = 0
            return
        q = ATT[al >> 4]
        bp = BLACK_POINT
        for j in (i, i + 1, i + 2):
            v = fl[j]
            if v > bp:
                fl[j] = bp + (((v - bp) * q) >> 8)
            v = fm[j]
            if v > bp:
                fm[j] = bp + (((v - bp) * q) >> 8)

    def _draw_flame(self, fa, fl, fm):
        t = self.t
        H = self.H
        y0 = self.fy0
        cx0 = self.cx
        W0 = self.W0
        lean_px = self.lean * FLAME_LEAN * SX
        tex = self.tex
        lut = FLAME_LUT
        cover = self._cover
        foff = self.foff
        nbn = self.near_bytes
        dirty = self.dirty
        hdr = self.hdr if HDR_MODE else None
        s1 = self.scroll1
        s2 = self.scroll2
        ny = 1.0 / SY                   # noise rows per panel row (reference density)
        nk0 = FLAME_NOISE / 510.0
        hdr_k = HDR_PEAK * (0.75 + 0.25 * self.light_i) / (1.0 - HDR_HEAT)
        sin = math.sin
        y_lo = int(y0)
        y_hi = int(y0 + H * 1.06) + 1
        if y_hi > ROWS - 1:
            y_hi = ROWS - 1
        wob_ph = t * 8.7
        breath_ph = t * 11.3
        wob_amp = 0.55 * SX
        core_var = FLAME_CORE_VAR * (0.8 + 0.4 * self.light_i)
        core_ph = t * 6.1
        core_skew = 0.22 * sin(t * 2.3) + 0.12 * sin(t * 3.7)
        for y in range(y_lo, y_hi + 1):
            h = (y + 0.5 - y0) / H
            if h < 0.0:
                continue
            if h < 0.32:
                prof = 0.66 + 1.06 * h - 1.0 * h * h
            else:
                kk = 1.0 - (h - 0.32) * 1.38
                if kk <= 0.0:
                    break
                prof = kk ** 0.8
            w = W0 * prof * (1.0 + 0.07 * sin(breath_ph + y * 1.7))
            if w < 0.45:
                w = 0.45
            cx = cx0 + lean_px * h * h + wob_amp * h * sin(h * 6.0 - wob_ph)
            # Core variation: heat pulses rising through the body, and a slow sideways
            # wander of the hot centre (skews the radial profile; strongest low down)
            low = 1.0 - h if h < 1.0 else 0.0
            hc = 1.10 - 0.66 * h + core_var * low * sin(h * 8.5 - core_ph)
            skew = core_skew * low
            nk = (0.22 + 0.9 * h) * nk0
            # Noise rows (vertical interpolation keeps the upward scroll sub-pixel smooth)
            yy = (y * ny - s1) % 64.0
            yi = int(yy)
            f1 = int((yy - yi) * 256)
            r0 = (yi & 63) << 4
            r1 = ((yi + 1) & 63) << 4
            yy = (y * ny * 1.9 - s2) % 64.0
            yi = int(yy)
            f2 = int((yy - yi) * 256)
            r2 = (yi & 63) << 4
            r3 = ((yi + 1) & 63) << 4
            inv_w = 1.0 / w
            xa = int(cx - w + 0.5)
            xb = int(cx + w + 0.5)
            if xa < 0:
                xa = 0
            if xb > COLS - 1:
                xb = COLS - 1
            for x in range(xa, xb + 1):
                u = (x - cx) * inv_w
                q = 1.0 - u * u + skew * u
                if q <= 0.0:
                    continue
                xi = x & 15
                a = tex[r0 + xi]
                n = a + (((tex[r1 + xi] - a) * f1) >> 8)
                xi = (x + 7) & 15
                a = tex[r2 + xi]
                n += a + (((tex[r3 + xi] - a) * f2) >> 8)
                heat = hc * q - n * nk
                if heat <= 0.0:
                    continue
                li = int(heat * 63.0)
                if li > 63:
                    li = 63
                c = lut[li]
                p = x * ROWS + y
                i = foff[p]
                if c[3] >= 248:             # opaque body: inline fast path
                    fa[i] = c[0]
                    fa[i + 1] = c[1]
                    fa[i + 2] = c[2]
                    fl[i] = fl[i + 1] = fl[i + 2] = 0
                    fm[i] = fm[i + 1] = fm[i + 2] = 0
                    if i >= nbn:
                        dirty.append(i)
                else:
                    cover(fa, fl, fm, i, c[0], c[1], c[2], c[3])
                if hdr is not None and heat > HDR_HEAT:
                    e = (heat - HDR_HEAT) * hdr_k
                    hdr.append((p, int(e), int(e * 0.80), int(e * 0.36)))

    def _splat(self, fa, fl, fm, px, py, c0, c1, c2, al):
        """Bilinear (sub-pixel) splat of a small light-emitting blob."""
        if px < 0.0 or py < 0.0:
            return
        x0 = int(px)
        y0 = int(py)
        fx = px - x0
        fy = py - y0
        cover = self._cover
        foff = self.foff
        for xx, wx in ((x0, 1.0 - fx), (x0 + 1, fx)):
            if xx >= COLS:
                continue
            for yy, wy in ((y0, 1.0 - fy), (y0 + 1, fy)):
                if yy >= ROWS:
                    continue
                a = int(al * wx * wy)
                if a > 6:
                    cover(fa, fl, fm, foff[xx * ROWS + yy], c0, c1, c2, a)

    def _draw_tongues(self, fa, fl, fm):
        lut = FLAME_LUT
        for g in self.tongues:
            f = 1.0 - g[3] / g[4]
            heat = g[5] * f
            c = lut[int(heat * 63.0)]
            self._splat(fa, fl, fm, g[0], g[1], c[0], c[1], c[2], int(250 * (0.4 + 0.6 * f)))

    def _draw_embers(self, fa, fl, fm):
        hdr = self.hdr if HDR_MODE else None
        for e in self.embers:
            f = 1.0 - e[4] / e[5]
            tw = 0.75 + 0.25 * math.sin(e[4] * 23.0 + e[6])
            g = int(90 + 120 * f)
            self._splat(fa, fl, fm, e[0], e[1], 255, g, int(30 * f), int(255 * min(1.0, 1.6 * f) * tw))
            if hdr is not None and f > 0.25:
                x = int(e[0] + 0.5)
                y = int(e[1] + 0.5)
                if 0 <= x < COLS and 0 <= y < ROWS:
                    k = HDR_PEAK * 0.85 * (f - 0.25) / 0.75 * tw
                    hdr.append((x * ROWS + y, int(k), int(k * (0.30 + 0.35 * f)), int(k * 0.06)))

    def _draw_smoke(self, fa, fl, fm):
        """Splat puffs into a density buffer (bilinear, sub-pixel), then composite each
        touched pixel once: overlapping puffs build a continuous ribbon without over-darkening."""
        dens = self.dens
        touched = []
        rows = ROWS
        cols = COLS
        spread_k = 1.1 * SX
        wk = SMOKE_DENSITY
        for p in self.smoke:
            py = p[1]
            if py < 0.0:
                continue
            age = p[2]
            r = age / p[3]
            fade = age * 3.0
            if fade > 1.0:
                fade = 1.0
            w = wk * p[4] * fade * (1.0 - r) * (1.0 - 0.5 * r)
            if w < 4.0:
                continue
            sp = r * spread_k
            if sp > 0.35:                       # older puffs widen into two soft lobes
                xs = (p[0] - sp, p[0] + sp)
                w *= 0.55
            else:
                xs = (p[0],)
            y0 = int(py)
            fy = py - y0
            w1 = w * fy
            w0 = w - w1
            top_ok = y0 + 1 < rows
            if y0 >= rows:
                continue
            for px in xs:
                if px < 0.0:
                    continue
                x0 = int(px)
                fx = px - x0
                for xx, wx in ((x0, 1.0 - fx), (x0 + 1, fx)):
                    if xx >= cols:
                        continue
                    q = xx * rows + y0
                    v = int(w0 * wx)
                    if v > 0:
                        d = dens[q]
                        if d == 0:
                            touched.append(q)
                        d += v
                        dens[q] = d if d < 255 else 255
                    v = int(w1 * wx)
                    if v > 0 and top_ok:
                        q += 1
                        d = dens[q]
                        if d == 0:
                            touched.append(q)
                        d += v
                        dens[q] = d if d < 255 else 255
        if not touched:
            return
        cover = self._cover
        foff = self.foff
        y_base = self.tip_y
        span = 1.0 / max(1.0, ROWS - y_base)
        wr, wg, wb = SMOKE_WARM
        dr = SMOKE_COOL[0] - wr
        dg = SMOKE_COOL[1] - wg
        db = SMOKE_COOL[2] - wb
        amax = SMOKE_ALPHA * 256.0 / 255.0
        for q in touched:
            d = dens[q]
            dens[q] = 0
            h = (q % rows - y_base) * span
            if h < 0.0:
                h = 0.0
            elif h > 1.0:
                h = 1.0
            al = int(d * amax * (1.0 - 0.35 * h))
            if al < 4:
                continue
            cover(fa, fl, fm, foff[q], int(wr + dr * h), int(wg + dg * h), int(wb + db * h), al)


# =============================================================================
# Main Animation Loop
# =============================================================================
def frame_luts(acl, frac, intensity):
    """Return (la, lb, lc) for this frame; scales sum below 1.0 so flush_near never clips.

    Flicker intensity and the blend between the two nearest light frames are folded into
    the light-slot LUTs, which are cached by quantized scale (no per-frame pow() calls).
    """
    sa = BRIGHTNESS * acl
    sl = BRIGHTNESS * acl * intensity
    tot = sa + sl
    if tot > 0.98:
        sa *= 0.98 / tot
        sl *= 0.98 / tot
    return (lut_for(int(sa * LUT_Q + 0.5)),
            lut_for(int(sl * (1.0 - frac) * LUT_Q + 0.5)),
            lut_for(int(sl * frac * LUT_Q + 0.5)))


class Output:
    """Per-frame LED output: three-slot flush of the lit region, sparse far-wall updates."""

    def __init__(self, torch):
        self.torch = torch
        self.la = None
        self.far_base = 0

    def flush(self, acl, frac, intensity):
        """Write np.buf for this frame; returns the estimated summed output levels."""
        tr = self.torch
        la, lb, lc = frame_luts(acl, frac, intensity)
        total = flush_near(tr.fa, tr.fl, tr.fm, la, lb, lc, tr.idx_near)
        if la is not self.la:
            # Ambient LUT changed (first frame / ACL step): rewrite the whole far wall
            self.la = la
            self.far_base = flush_far_all(tr.fa, tr.amb, la, tr.near_bytes, tr.idxf)
        else:
            flush_far(tr.fa, tr.amb, la, tr.dirty_prev, tr.idxf)    # restore last frame's overlays
        return total + self.far_base + flush_far(tr.fa, tr.amb, la, tr.dirty, tr.idxf)

    def hdr(self, est_ma, acl):
        """Apply HDR cores within the remaining budget; returns the added mA."""
        tr = self.torch
        if not tr.hdr:
            return 0.0
        added = apply_hdr(tr.hdr, ACTIVE_BUDGET_MA - est_ma, acl) * MA_PER_LEVEL
        nbn = tr.near_bytes
        foff = tr.foff
        for h in tr.hdr:                # far HDR pixels must be restored next frame
            i = foff[h[0]]
            if i >= nbn:
                tr.dirty.append(i)
        return added


def main():
    print(
        "Starting Wall Torch (%s: %dx%d visible, %d LEDs) on GP%d | HDR=%s | max=%dmA"
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, PIN_NUM,
           "ON" if HDR_MODE else "OFF", MAX_CURRENT_MA)
    )
    print("Mode: %s" % ("MicroPython Hardware" if IS_MICROPYTHON else "Desktop ANSI Terminal"))
    print("Press Ctrl+C to stop.")
    clear_strip()
    torch = Torch()
    out = Output(torch)
    gc.collect()
    if IS_MICROPYTHON:
        print("Lit pixels %d / %d | heap free %d" % (torch.near_bytes // 3, NUM_PIXELS, gc.mem_free()))

    acl = 1.0
    last = ticks_ms()
    fps_t = last
    fps_n = 0
    fps = 0.0
    rep_t = last
    cpu_sum = 0
    cpu_n = 0
    cpu_max = 0

    try:
        while True:
            frame_start = ticks_ms()
            cpu_t0 = ticks_us()
            dt_ms = ticks_diff(frame_start, last)
            if dt_ms <= 0:
                dt_ms = FRAME_DELAY_MS
            elif dt_ms > 200:
                dt_ms = 200
            last = frame_start

            torch.update(dt_ms / 1000.0)
            frac, inten = torch.render()
            total = out.flush(acl, frac, inten)

            # Automatic current limiter (enforced before np.write on over-budget frames)
            est_ma = total * MA_PER_LEVEL
            if est_ma > ACTIVE_BUDGET_MA:
                acl = max(0.2, acl * ACTIVE_BUDGET_MA / est_ma) * 0.97
                est_ma = out.flush(acl, frac, inten) * MA_PER_LEVEL
            elif acl < 1.0 and est_ma < ACTIVE_BUDGET_MA * 0.85:
                acl = min(1.0, acl * 1.01)
            est_ma += out.hdr(est_ma, acl)

            cpu_us = ticks_diff(ticks_us(), cpu_t0)
            cpu_sum += cpu_us
            cpu_n += 1
            if cpu_us > cpu_max:
                cpu_max = cpu_us
            fps_n += 1
            if ticks_diff(frame_start, fps_t) >= 1000:
                fps = fps_n * 1000.0 / ticks_diff(frame_start, fps_t)
                fps_t = frame_start
                fps_n = 0
            if REPORT_S and IS_MICROPYTHON and ticks_diff(frame_start, rep_t) >= REPORT_S * 1000:
                gc.collect()
                print("[torch] %.1f FPS | python ms %.1f avg %.1f max | ~%d mA | acl %.2f | heap free %d" % (
                    fps, cpu_sum / 1000.0 / max(1, cpu_n), cpu_max / 1000.0,
                    int(est_ma + NUM_LEDS * LED_QUIESCENT_MA), acl, gc.mem_free()))
                rep_t = frame_start
                cpu_sum = 0
                cpu_n = 0
                cpu_max = 0
            if not IS_MICROPYTHON:
                np.set_status("%4.1f FPS | python %4.1f ms | ~%4d mA | light %.2f @ %.2f | smoke %d"
                              % (fps, cpu_us / 1000.0, int(est_ma + NUM_LEDS * LED_QUIESCENT_MA),
                                 inten, torch.light_pos, len(torch.smoke)))

            np.write()
            wait = FRAME_DELAY_MS - ticks_diff(ticks_ms(), frame_start)
            if wait > 0:
                sleep_ms(wait)

    except KeyboardInterrupt:
        print("\nWall Torch stopped. Turning off matrix LEDs.")
        clear_strip()
        if not IS_MICROPYTHON:
            sys.stdout.write("\033[?25h")


if __name__ == "__main__":
    main()
