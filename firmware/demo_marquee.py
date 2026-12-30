"""
demo_marquee.py -- Marquee: scrolling text with live information (coordinator scene).

Custom messages (split on "|", {icon} tokens allowed), the time and date, and, from the PC companion over UDP 5011
("marquee stream v1", lumitron_marquee_link), local weather, severe-weather alerts and news headlines. Without the
PC it still shows messages, time and date; it never shows an error on the LEDs.

Rendering: an item becomes column masks in ONE reused array("H") (lumitron_glyphs); a virtual canvas (cols x rows,
or rows x cols when the reading direction is tilted) is drawn from them and copied to ctx.fb through a precomputed
index map. Every lit glyph pixel is splatted with sub-pixel weights (smooth) or at integer positions (crisp, one
pixel per 1/2/3.. frames) into a coverage list; coverage is mapped to brightness in linear light
(gamma 2.2 = lumitron_out.LED_GAMMA), so the total light of a moving line stays constant (~1% frame to frame,
vs ~14% at gamma 1.6, which read as shimmer); SNAP16 keeps most frames on whole pixels. The position is a function of ctx.now_ms().

Styles   ticker, cards, departure (split-flap board), stacked (vertical sign), drum (cylinder), wave, diagonal
Themes   amber, broadway, neon, matrix, ice, sunset, rainbow, vaporwave, custom; backgrounds stay dim and keep a
         1-px dark keep-out around glyphs. Alerts are red in every theme.
Params   see scenes.SCENES["marquee"]["options"]; they can change live (applied at the next item, or at once when
         the look changes).
"""

import math

import lumitron_glyphs as glyphs
import lumitron_marquee_link
import lumitron_run
import lumitron_time

try:
    from array import array
except ImportError:  # pragma: no cover
    from uarray import array

TITLE = "MARQUEE"
BRIGHTNESS = 0.18
FRAME_MS = 33
HIDE_OVERLAYS = ("clock", "marquee")   # the marquee owns the display (hide overlays)
UDP_PORT = lumitron_marquee_link.DEFAULT_UDP_PORT

BUF_COLS = 2048
MAX_CELLS = 600
PX_PER_S = 12.0
DRUM_MAG = 2.4      # rotating drum: text magnification at the front of the drum (it shrinks toward the edges)
DRUM_ARC = 1.40     # rotating drum: the edge columns look at the drum this far round (radians, ~80 degrees)
STATIC_MIN_MS = 60
MAX_RUN_COLS = 1500

STYLES = ("ticker", "cards", "departure", "stacked", "drum", "wave", "diagonal")
THEMES = ("amber", "broadway", "neon", "matrix", "ice", "sunset", "rainbow", "vaporwave", "custom")
ORIENTS = ("upright", "left", "right")
FONTS = ("auto", "tiny", "classic", "bold", "tall", "big")
ANCHORS = ("top", "middle", "bottom")
ALIGNS = ("left", "center", "right")
NEWS = ("off", "bbc", "npr", "guardian", "aljazeera", "nyt", "cnbc", "ars", "verge", "wired", "science", "espn",
        "hn", "local", "custom")
DEFAULT_MESSAGE = "Hello from Lumitron {heart}"
DEFAULT_COLOR = (255, 180, 60)

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
CFG_POLL_MS = 250   # how often a running item re-reads ctx.params
NB_NONE = 0xFFFF    # end marker in the 8-slot neighbour table


def _halo_py(par, bufs):
    """Keep-out / glow pass: paint every unlit 8-neighbour of the touched pixels with (h0, h1, h2).
    par = array("i", [n_touched, h0, h1, h2]); bufs = (touched, cov, nb, imap, fb)."""
    n, h0, h1, h2 = par[0], par[1], par[2], par[3]
    tou, cov, nb, imap, fb = bufs
    for k in range(n):
        j = tou[k] << 3
        e = j + 8
        while j < e:
            nn = nb[j]
            if nn == NB_NONE:
                break
            if not cov[nn]:
                o = imap[nn]
                fb[o] = h0
                fb[o + 1] = h1
                fb[o + 2] = h2
            j += 1


def _build_halo():
    """The halo pass as a viper kernel (it was ~2/3 of the frame in bytecode on the board), self-tested against
    _halo_py; Python fallback when viper is missing or disagrees (firmware/README: viper rules)."""
    if not lumitron_run.IS_MICROPYTHON:
        return _halo_py, "python"
    try:
        import micropython

        @micropython.viper
        def _halo_viper(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821
            n = int(par[0])
            h0 = int(par[1])
            h1 = int(par[2])
            h2 = int(par[3])
            tou = ptr16(bufs[0])  # noqa: F821
            cov = ptr16(bufs[1])  # noqa: F821
            nb = ptr16(bufs[2])  # noqa: F821
            imap = ptr16(bufs[3])  # noqa: F821
            fb = ptr8(bufs[4])  # noqa: F821
            k = 0
            while k < n:
                j = int(tou[k]) << 3
                e = j + 8
                while j < e:
                    nn = int(nb[j])
                    if nn == 0xFFFF:
                        break
                    if int(cov[nn]) == 0:
                        o = int(imap[nn])
                        fb[o] = h0
                        fb[o + 1] = h1
                        fb[o + 2] = h2
                    j += 1
                k += 1

        vw, vh = 5, 4
        nb = _nb_table(vw, vh)
        imap = array("H", [i * 3 for i in range(vw * vh)])
        cov = array("H", [0] * (vw * vh))
        for i in (6, 7, 13):
            cov[i] = 200
        tou = array("H", [6, 7, 13])
        par = array("i", [3, 11, 22, 33])
        fv = bytearray(vw * vh * 3)
        fp = bytearray(vw * vh * 3)
        _halo_viper(par, (tou, cov, nb, imap, fv))
        _halo_py(par, (tou, cov, nb, imap, fp))
        if fv != fp or not any(fv):
            raise ValueError("halo self-test mismatch")
        return _halo_viper, "viper"
    except Exception as e:
        print("[demo_marquee] viper halo unavailable (%s); using Python" % e)
        return _halo_py, "python"


def _nb_table(vw, vh):
    """8 slots per canvas pixel: its neighbour indices, NB_NONE-terminated."""
    nb = array("H", [NB_NONE] * (vw * vh * 8))
    for i in range(vw * vh):
        y, x = divmod(i, vw)
        j = i * 8
        for yy in (y - 1, y, y + 1):
            for xx in (x - 1, x, x + 1):
                if (yy != y or xx != x) and 0 <= yy < vh and 0 <= xx < vw:
                    nb[j] = yy * vw + xx
                    j += 1
    return nb


HALO, HALO_KERNEL = _build_halo()

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# sub-pixel coverage (0..256) -> brightness scale (0..255), mixed in linear light: must match the LED gamma of
# lumitron_out, or the summed light of a glyph straddling two pixels dips and the text shimmers while it moves
BLEND_GAMMA = 2.2
GT = bytearray(257)
for _v in range(257):
    GT[_v] = int(255.0 * ((_v / 256.0) ** (1.0 / BLEND_GAMMA)) + 0.5) if _v < 256 else 255
ZERO3 = b"\x00\x00\x00"
# Sub-pixel fraction (1/16 px) -> blend weight: snaps to the nearest pixel outside a narrow band around the half
# pixel, so 1-px strokes and gaps stay crisp most of the time yet motion still eases between pixels.
SNAP16 = bytes(int(16.0 * min(1.0, max(0.0, (_i / 16.0 - 0.22) / 0.56)) + 0.5) for _i in range(17))

ALERT_RGB = (255, 56, 48)
ALERT_BG = (40, 4, 3)
AMBER = (255, 176, 40)
BROADWAY = (255, 226, 170)
NEON = ((255, 70, 190), (50, 225, 255))
MATRIX = (110, 255, 130)
TINT_MIX = 0.62


def _hsv(h, s, v):
    i = int(h * 6.0) % 6
    f = h * 6.0 - int(h * 6.0)
    p, q, t = v * (1 - s), v * (1 - s * f), v * (1 - s * (1 - f))
    r, g, b = ((v, t, p), (q, v, p), (p, v, t), (p, q, v), (t, p, v), (v, p, q))[i]
    return int(r * 255), int(g * 255), int(b * 255)


HUE = [_hsv(i / 64.0, 0.85, 1.0) for i in range(64)]
HR = bytes(c[0] for c in HUE)
HG = bytes(c[1] for c in HUE)
HB = bytes(c[2] for c in HUE)


def _mix(a, b, f):
    return (int(a[0] + (b[0] - a[0]) * f), int(a[1] + (b[1] - a[1]) * f), int(a[2] + (b[2] - a[2]) * f))


def _ease(x):
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    return x * x * (3.0 - 2.0 * x)


# --- parameters ----------------------------------------------------------------------------------------------
def _choice(v, allowed, default):
    return v if isinstance(v, str) and v in allowed else default


def _bool(v, default):
    return v if isinstance(v, bool) else default


def _num(v, lo, hi, default):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return default
    v = float(v)
    if v != v:
        return default
    return lo if v < lo else (hi if v > hi else v)


def _color(v, default):
    if isinstance(v, (list, tuple)) and len(v) == 3:
        try:
            return tuple(max(0, min(255, int(x))) for x in v)
        except (TypeError, ValueError):
            return default
    return default


def _offset(v, default=(0, 0)):
    if isinstance(v, (list, tuple)) and len(v) == 2:
        try:
            dx = int(v[0])
            dy = int(v[1])
            if not isinstance(v[0], bool) and not isinstance(v[1], bool):
                return (max(-64, min(64, dx)), max(-64, min(64, dy)))
        except (TypeError, ValueError):
            pass
    return default


def read_cfg(params, default_show_time=True, default_anchor="middle"):
    """Sanitised snapshot of ctx.params or overlay settings (garbage values fall back to defaults)."""
    g = params.get
    msg = g("message", DEFAULT_MESSAGE)
    if not isinstance(msg, str):
        msg = DEFAULT_MESSAGE
    raw_news = g("news", "off")
    news_on = isinstance(raw_news, str) and raw_news.strip().lower() not in ("", "off")
    style = _choice(g("style", "ticker"), STYLES, "ticker")
    orient = _choice(g("orientation", "upright"), ORIENTS, "upright")
    font = _choice(g("font", "auto"), FONTS, "auto")
    anchor = _choice(g("anchor", default_anchor), ANCHORS, default_anchor)
    align = _choice(g("align", "center"), ALIGNS, "center")
    offs = g("offsets")
    mkey = "%s:%s:%s:%s" % (style, orient, font, align if style == "stacked" else anchor)
    if isinstance(offs, dict) and offs:
        raw_off = offs.get(mkey, (0, 0))
    else:
        raw_off = g("offset", (0, 0))
    return {
        "message": msg[:200],
        "show_time": _bool(g("show_time", default_show_time), default_show_time),
        "clock_24h": _bool(g("clock_24h", False), False),
        "weather": _bool(g("weather", True), True),
        "news": news_on,
        "style": style,
        "dashboard": _bool(g("dashboard", False), False),
        "orient": orient,
        "font": font,
        "anchor": anchor,
        "align": align,
        "offset": _offset(raw_off),
        "wave_amp": int(_num(g("wave_amp", 2), 1, 5, 2) + 0.5),
        "diag_angle": int(round(_num(g("diag_angle", 25), -45, 45, 25))),
        "drum_mag": _num(g("drum_mag", DRUM_MAG), 1.0, 3.5, DRUM_MAG),
        "card_step": int(_num(g("card_step", 100), 25, 100, 100) + 0.5),
        "card_pan": _bool(g("card_pan", False), False),
        "theme": _choice(g("theme", "amber"), THEMES, "amber"),
        "color": _color(g("color", DEFAULT_COLOR), DEFAULT_COLOR),
        "smooth": _bool(g("smooth", True), True),
        "speed": _num(g("speed", 1.0), 0.25, 3.0, 1.0),
        "hold": _num(g("hold", 3), 0.0, 10.0, 3.0),
    }


def look_sig(c):
    return (c["style"], c["dashboard"], c["orient"], c["font"], c["anchor"], c["align"], c["offset"],
            c["wave_amp"], c["diag_angle"], c["drum_mag"], c["card_step"], c["card_pan"],
            c["theme"], c["color"], c["smooth"], c["speed"], c["hold"])


def content_sig(c):
    return (c["message"], c["show_time"], c["clock_24h"], c["weather"], c["news"])


# --- playlist -------------------------------------------------------------------------------------------------
class Playlist:
    """Order of what to show. Items are (kind, text); clock/date text is made when they come up."""

    def __init__(self):
        self.seq = []
        self.alerts = []
        self.i = 0
        self.since = 0
        self.ai = 0
        self.fresh = True
        self.last = None

    def rebuild(self, cfg, feed, time_ok):
        customs = [(("custom"), t.strip()) for t in cfg["message"].split("|") if t.strip()]
        w_items, f_items, n_items, i_items, alerts = [], [], [], [], []
        if cfg["weather"]:
            w_items = [("weather", t) for k, p, t in feed if k == "w"]
            f_items = [("weather", t) for k, p, t in feed if k == "f"]
            alerts = [t for k, p, t in feed if k == "a"]
        if cfg["news"]:
            n_items = [("news", t) for k, p, t in feed if k == "n"]
        i_items = [("info", t) for k, p, t in feed if k == "i"]
        base = customs + w_items + f_items + i_items
        show_time = cfg["show_time"] and time_ok
        clock_on = show_time and not cfg["dashboard"]
        seq = []
        since_clock = 4
        flip = 0
        bi = ni = 0
        while (bi < len(base) or ni < len(n_items)) and len(seq) < 80:
            for _ in range(2):
                if bi < len(base):
                    seq.append(base[bi])
                    bi += 1
                    since_clock += 1
            for _ in range(2):
                if ni < len(n_items):
                    seq.append(n_items[ni])
                    ni += 1
                    since_clock += 1
            if show_time and since_clock >= 4:
                since_clock = 0
                if clock_on and flip % 2 == 0:
                    seq.append(("clock", None))
                else:
                    seq.append(("date", None))
                flip += 1
        if not seq:
            if show_time:
                seq = [("clock", None), ("date", None)] if clock_on else [("date", None)]
            else:
                seq = [("custom", "LUMITRON")]
        elif show_time and not any(k in ("clock", "date") for k, _ in seq):
            seq.append(("clock", None) if clock_on else ("date", None))
        if show_time and clock_on and seq[0][0] != "clock":
            seq.insert(0, ("clock", None))
        self.seq = seq
        if alerts != self.alerts:
            self.fresh = True
        self.alerts = alerts
        if self.i >= len(seq):
            self.i = 0

    def next(self):
        if self.alerts and (self.fresh or self.since >= 3):
            self.fresh = False
            self.since = 0
            a = self.alerts[self.ai % len(self.alerts)]
            self.ai += 1
            self.last = ("alert", None)
            return ("alert", a)
        self.since += 1
        seq = self.seq or [("custom", "LUMITRON")]
        it = seq[self.i % len(seq)]
        self.i += 1
        self.last = ("seq", None)
        return it

    def unget(self):
        """Undo the last next() (the caller did not use the item)."""
        if self.last is None:
            return
        if self.last[0] == "alert":
            self.ai -= 1
            self.fresh = True
        else:
            self.i -= 1
            self.since -= 1
        self.last = None


def item_text(kind, text, cfg):
    """Text of a playlist item (clock / date are read from the RTC now)."""
    if kind == "clock":
        t = lumitron_time.local_time()
        if cfg["clock_24h"]:
            return "%02d:%02d" % (t[3], t[4])
        hh, mm, pm = lumitron_time.hhmm(t, True)
        return "%s:%s %s" % (hh, mm, "PM" if pm else "AM")
    if kind == "date":
        t = lumitron_time.local_time()
        return "%s %s %d" % (DAYS[t[6] % 7], MONTHS[(t[1] - 1) % 12], t[2])
    return text or ""


# --- the scene ---------------------------------------------------------------------------------------------------
class Marquee:
    def __init__(self, ctx, link, overlay=False, cols=None, rows=None):
        self.ctx = ctx
        self.link = link
        self.overlay = bool(overlay)
        self.cols = ctx.cols if ctx is not None else int(cols)
        self.rows = ctx.rows if ctx is not None else int(rows)
        self.fb = ctx.fb if ctx is not None else None
        n = self.cols * self.rows
        self.buf = array("H", [0] * BUF_COLS)
        self.attr = bytearray(BUF_COLS)
        self.cells = array("H", [0] * (2 * MAX_CELLS))
        self.ncells = 0
        self.W = 0
        self.dbuf = array("H", [0] * 96) if not self.overlay else None
        self.dattr = bytearray(96) if not self.overlay else None
        self.cov = array("H", [0] * n)   # a buffer: the viper halo pass reads it
        self.hpar = array("i", [0, 0, 0, 0])
        self.tag = bytearray(n)
        self.atr = bytearray(n)
        self.touched = []
        self._sh_mark = bytearray(n)
        self._sh_gen = 0
        self._ov_cache = {}
        self._nb = None
        self._nb_key = None
        self._drum = None
        self.cfg = None
        self.lsig = None
        self.playlist = Playlist()
        self.csig = None
        self.fver = -1
        self.feed = []
        self.status = {}
        self.item_no = 0
        self.geo_key = None
        self.lines = []
        self.pages = []
        self.item_t = 0
        self.run_kind = "custom"
        self.anchor = "middle"
        self.align = "center"
        self.dx = 0
        self.dy = 0
        self.drum_mag = DRUM_MAG
        self.diag_slope = 0.0

    # ---- geometry / theme setup -------------------------------------------------------------------------------
    def setup(self, cfg):
        """(Re)build everything that depends on the look: canvas, font, theme backgrounds."""
        self.cfg = cfg
        self.lsig = look_sig(cfg)
        cols, rows = self.cols, self.rows
        orient = cfg["orient"]
        self.upright = orient == "upright"
        if self.upright:
            vw, vh = cols, rows
        else:
            vw, vh = rows, cols
        self.VW, self.VH = vw, vh
        imap = array("H", [0] * (vw * vh))
        pmap = array("H", [0] * (vw * vh))
        for vy in range(vh):
            for vx in range(vw):
                if orient == "upright":
                    fx, fr = vx, rows - 1 - vy
                elif orient == "left":
                    fx, fr = vy, vx
                else:
                    fx, fr = cols - 1 - vy, rows - 1 - vx
                px = fr * cols + fx
                pmap[vy * vw + vx] = px
                imap[vy * vw + vx] = px * 3
        self.imap = imap
        self.pmap = pmap
        self.zline = memoryview(bytes(max(vw, vh) * 3)) if not self.overlay else None
        self.smooth = cfg["smooth"]
        self.dash = (not self.overlay) and cfg["dashboard"] and self.upright
        self.anchor = cfg.get("anchor", "bottom" if self.overlay else "middle")
        self.align = cfg.get("align", "center")
        off = cfg.get("offset", (0, 0))
        self.dx, self.dy = int(off[0]), int(off[1])
        self.drum_mag = cfg.get("drum_mag", DRUM_MAG)
        self.wave_amp = cfg.get("wave_amp", 2)
        self.diag_angle = cfg.get("diag_angle", 25)
        self.card_step = cfg.get("card_step", 100)
        self.card_pan = bool(cfg.get("card_pan", False))
        theme = cfg["theme"]
        inset = 2 if theme == "broadway" and min(vw, vh) >= 16 and not self.overlay else 0
        self.cx0, self.cy0, self.cx1, self.cy1 = inset, inset, vw - inset, vh - inset
        self.style = "ticker" if self.dash else cfg["style"]
        self.rate16 = int(PX_PER_S * cfg["speed"] * 16)
        self.hold_ms = int(cfg["hold"] * 1000)
        self._pick_font(cfg)
        self._layout_lane()
        self._build_theme(cfg)

    def _pick_font(self, cfg):
        style = self.style
        vw, vh = self.VW, self.VH
        clip_h = self.cy1 - self.cy0
        small = min(self.cols, self.rows) < 16
        if self.dash:
            self.font = glyphs.get("classic" if vh >= 28 else "tiny")
            self.amp = 0
            self.reserve = 0
            return
        if small:
            prefs = ("tiny",) if self.upright else ("classic", "tiny")
            if style in ("cards", "departure", "stacked"):
                prefs = ("tiny",)
        elif self.upright:
            if style in ("cards", "departure"):
                prefs = ("tiny",)
            elif self.overlay:
                prefs = ("classic", "tiny")
            else:
                prefs = ("tall", "classic", "tiny")
        else:
            if style in ("cards", "departure"):
                prefs = ("classic", "tiny")
            elif style == "stacked":
                prefs = ("tall", "classic", "tiny")
            elif self.overlay:
                prefs = ("classic", "tall", "tiny")
            else:
                prefs = ("big", "tall", "classic", "tiny")
        want = cfg["font"]
        if want != "auto":
            order = ("big", "tall", "bold", "classic", "tiny")
            prefs = order[order.index(want):] if want in order else prefs
        lanes = style in ("ticker", "drum", "wave", "diagonal")
        chosen = "tiny"
        for name in prefs:
            f = glyphs.get(name)
            if style in ("wave", "diagonal"):
                ok = (clip_h - f.cell) // 2 >= 2
            elif style == "drum":
                # room for the magnified front (auto: and two letters across it)
                dmag = self.drum_mag
                ok = f.cell * dmag + 2 <= clip_h and (want != "auto" or
                                                      (f.space + 1) * dmag * 2 <= (self.cx1 - self.cx0) + 2)
            elif lanes:
                ok = f.cell <= clip_h
            elif style in ("cards", "departure"):
                ok = f.cell <= clip_h
            else:
                ok = f.cell <= (self.cx1 - self.cx0) + 8
            if ok:
                chosen = name
                break
        self.font = glyphs.get(chosen)
        room = (clip_h - self.font.cell) // 2
        self.amp = min(self.wave_amp, room) if style == "wave" else 0
        if style == "diagonal" and room > 0:
            half_w = max(1.0, (self.cx1 - self.cx0) / 2.0)
            raw_s = math.tan(math.radians(self.diag_angle))
            max_s = room / half_w
            self.diag_slope = max(-max_s, min(max_s, raw_s))
            self.reserve = min(room, int(round(abs(self.diag_slope) * half_w)))
        else:
            self.diag_slope = 0.0
            self.reserve = 0

    def _layout_lane(self):
        f = self.font
        vh = self.VH
        if self.dash:
            lane_top = vh - f.cell
            self.lane_y = lane_top
            return
        if self.anchor == "top":
            pad = 1 if self.overlay else 0
            base = self.cy0 + self.amp + self.reserve + pad
        elif self.anchor == "bottom":
            pad = 1 if self.overlay else 0
            base = self.cy1 - f.cell - self.amp - self.reserve - pad
        else:
            base = self.cy0 + ((self.cy1 - self.cy0) - f.cap) // 2
        self.lane_y = base - self.dy

    def _build_theme(self, cfg):
        vw, vh = self.VW, self.VH
        n = vw * vh
        imap = self.imap
        theme = cfg["theme"]
        self.theme = theme
        fbn = self.cols * self.rows * 3
        bg = None if self.overlay else bytearray(fbn)
        bga = None if self.overlay else bytearray(fbn)
        self.keepout = False
        self.halo = None
        self.dynamic = False
        self.rain = None
        self.bulbs = None
        self.cmode = 0
        self.fc = AMBER
        self.fc2 = AMBER
        self.pr = self.pg = self.pb = None
        self.hue = False
        # alert wash (all themes)
        if bga is not None:
            for i in range(n):
                o = imap[i]
                bga[o], bga[o + 1], bga[o + 2] = ALERT_BG
        lane_mid = self.lane_y + self.font.cap // 2 if not self.dash else vh // 2
        if self.style in ("ticker", "drum", "wave", "diagonal") and not self.dash:
            g0 = max(0, lane_mid - self.font.cell // 2 - self.amp - self.reserve)
            g1 = min(vh - 1, lane_mid + self.font.cell // 2 + self.amp + self.reserve)
        else:
            g0, g1 = 0, vh - 1
        if g1 <= g0:
            g1 = g0 + 1
        if theme == "amber":
            self.fc = AMBER
            self.keepout = True
            if bg is not None:
                dim = (34, 22, 5)
                for i in range(n):
                    o = imap[i]
                    bg[o], bg[o + 1], bg[o + 2] = dim
        elif theme == "broadway":
            self.fc = BROADWAY
            self.keepout = True
            if bg is not None:
                self._build_bulbs(bg)
        elif theme == "neon":
            self.fc, self.fc2 = NEON
            self.halo = True
        elif theme == "matrix":
            self.fc = MATRIX
            self.keepout = True
            if not self.overlay:
                self._build_rain()
        elif theme == "custom":
            self.fc = cfg["color"]
        else:
            pr = bytearray(n)
            pg = bytearray(n)
            pb = bytearray(n)
            self.cmode = 1
            for i in range(n):
                y, x = divmod(i, vw)
                if theme == "ice":
                    c = _mix((240, 250, 255), (90, 190, 255), abs(x - (vw - 1) / 2.0) / (vw / 2.0))
                elif theme == "sunset":
                    t = (y - g0) / float(g1 - g0)
                    t = 0.0 if t < 0 else (1.0 if t > 1 else t)
                    c = _mix((255, 205, 60), (255, 112, 80), t * 2) if t < 0.5 else _mix((255, 112, 80), (225, 50, 150), t * 2 - 1)
                elif theme == "vaporwave":
                    t = x / float(max(1, vw - 1))
                    c = _mix((255, 110, 200), (170, 110, 255), t * 2) if t < 0.5 else _mix((170, 110, 255), (90, 230, 255), t * 2 - 1)
                else:   # rainbow
                    c = (255, 255, 255)
                pr[i], pg[i], pb[i] = c
            self.pr, self.pg, self.pb = pr, pg, pb
            if theme == "rainbow":
                self.cmode = 2
                self.hue = True
                self.dynamic = True
            if theme == "vaporwave":
                self.keepout = True
                if bg is not None:
                    for i in range(n):
                        if (i // vw) & 1:
                            o = imap[i]
                            bg[o], bg[o + 1], bg[o + 2] = (30, 10, 36)
        if theme != "neon":
            self.fc2 = self.fc
        self.bg = bg
        self.bga = bga
        self.cur_bg = bg
        self.cur_alert = False

    def _build_bulbs(self, bg):
        cols, rows = self.cols, self.rows
        if min(cols, rows) < 16:
            return
        per = []
        for x in range(cols):
            per.append((0, x))
        for y in range(1, rows):
            per.append((y, cols - 1))
        for x in range(cols - 2, -1, -1):
            per.append((rows - 1, x))
        for y in range(rows - 2, 0, -1):
            per.append((y, 0))
        offs = array("H", [(y * cols + x) * 3 for y, x in per])
        for o in offs:
            bg[o], bg[o + 1], bg[o + 2] = (26, 19, 7)
        self.bulbs = offs
        self.dynamic = True

    def _build_rain(self):
        import random
        cols, rows = self.cols, self.rows
        n = max(3, cols // 3)
        self.rain = []
        used = []
        for _ in range(n):
            x = random.getrandbits(8) % cols
            tries = 0
            while x in used and tries < 8:
                x = random.getrandbits(8) % cols
                tries += 1
            used.append(x)
            sp = 5 + random.getrandbits(8) % 8
            ph = random.getrandbits(10) % (rows + 10)
            self.rain.append((x, sp, ph))
        self.dynamic = True

    # ---- frame helpers ---------------------------------------------------------------------------------------------
    def begin(self, now):
        fb = self.fb
        fb[:] = self.cur_bg
        if not self.cur_alert:
            if self.rain is not None:
                self._draw_rain(now)
            if self.bulbs is not None:
                self._draw_bulbs(now)
        if self.theme == "neon":
            self._neon_flicker()

    def _draw_rain(self, now):
        fb = self.fb
        cols, rows = self.cols, self.rows
        span = rows + 8
        for x, sp, ph in self.rain:
            head = (now * sp / 1000.0 + ph) % span          # distance fallen from the top
            for k in range(6):
                y = int(head) - k                            # rows from the top
                if 0 <= y < rows:
                    o = ((rows - 1 - y) * cols + x) * 3
                    v = 38 - k * 6 if k else 46
                    fb[o + 1] = v
                    fb[o] = v // 5
                    fb[o + 2] = v // 4

    def _draw_bulbs(self, now):
        fb = self.fb
        offs = self.bulbs
        step = now // 90
        for k in range(len(offs)):
            if (k - step) % 4 == 0:
                o = offs[k]
                fb[o], fb[o + 1], fb[o + 2] = (120, 88, 30)

    def _neon_flicker(self):
        t = self.item_t
        if t < 520:
            on = not (t < 70 or 130 <= t < 190 or 250 <= t < 280 or 330 <= t < 345)
            k = 1.0 if on else 0.12
        else:
            k = 1.0
        a = NEON[self.item_no & 1]
        b = NEON[(self.item_no + 1) & 1]
        self.fc = (int(a[0] * k), int(a[1] * k), int(a[2] * k))
        self.fc2 = (int(b[0] * k), int(b[1] * k), int(b[2] * k))

    def put(self, m, xi, fx, yi, fy, sh, tg, at):
        """Splat one column mask (bit r = row yi + r) at sub-pixel offsets (fx, fy in 1/16 px), shade 0..16."""
        cov = self.cov
        tou = self.touched
        tag, atr = self.tag, self.atr
        vw = self.VW
        x0, x1, y0, y1 = self.cx0, self.cx1, self.cy0, self.cy1
        fx = SNAP16[fx]
        fy = SNAP16[fy]
        wa = 16 - fx
        r = 0
        while m:
            if m & 1:
                y = yi + r
                if fy == 0:
                    if y0 <= y < y1:
                        i = y * vw + xi
                        if wa and x0 <= xi < x1:
                            c = cov[i]
                            if not c:
                                tou.append(i)
                            c += wa * sh
                            cov[i] = 256 if c > 256 else c
                            tag[i] = tg
                            atr[i] = at
                        if fx and x0 <= xi + 1 < x1:
                            i += 1
                            c = cov[i]
                            if not c:
                                tou.append(i)
                            c += fx * sh
                            cov[i] = 256 if c > 256 else c
                            tag[i] = tg
                            atr[i] = at
                else:
                    for yy in (y, y + 1):
                        wy = 16 - fy if yy == y else fy
                        if wy and y0 <= yy < y1:
                            for xx in (xi, xi + 1):
                                wx = wa if xx == xi else fx
                                if wx and x0 <= xx < x1:
                                    i = yy * vw + xx
                                    c = cov[i]
                                    if not c:
                                        tou.append(i)
                                    c += (wx * wy * sh) >> 4
                                    cov[i] = 256 if c > 256 else c
                                    tag[i] = tg
                                    atr[i] = at
            m >>= 1
            r += 1

    def _nbrs(self, vw, vh):
        """The neighbour table, built once per canvas size."""
        if self._nb is None or self._nb_key != (vw, vh):
            self._nb, self._nb_key = _nb_table(vw, vh), (vw, vh)
        return self._nb

    def finish(self):
        """Colour and write every touched pixel (and the keep-out / halo around them)."""
        tou = self.touched
        if not tou:
            return
        fb = self.fb
        bg = self.cur_bg
        imap = self.imap
        cov = self.cov
        vw, vh = self.VW, self.VH
        alert = self.cur_alert
        if self.keepout or alert or self.halo:
            halo = ZERO3
            if self.halo and not alert:
                f, f2 = self.fc, self.fc2
                halo = bytes(((f[0] + f2[0]) * 20 // 255, (f[1] + f2[1]) * 20 // 255, (f[2] + f2[2]) * 20 // 255))
            hp = self.hpar
            hp[0] = len(tou)
            hp[1], hp[2], hp[3] = halo[0], halo[1], halo[2]
            HALO(hp, (array("H", tou), cov, self._nbrs(vw, vh), imap, fb))
        mode = 0 if alert else self.cmode
        fc = ALERT_RGB if alert else self.fc
        fc2 = ALERT_RGB if alert else self.fc2
        pr, pg, pb = self.pr, self.pg, self.pb
        tag, atr = self.tag, self.atr
        rgb = glyphs.ICON_RGB
        for i in tou:
            v = cov[i]
            cov[i] = 0
            at = atr[i]
            if mode == 0:
                r, g, b = fc2 if (at & 0x40) else fc
            elif mode == 1:
                r, g, b = pr[i], pg[i], pb[i]
            else:
                h = tag[i]
                r, g, b = HR[h], HG[h], HB[h]
            tn = at & 0x3F
            if tn:
                tc = rgb[tn - 1]
                r = int(r + (tc[0] - r) * TINT_MIX)
                g = int(g + (tc[1] - g) * TINT_MIX)
                b = int(b + (tc[2] - b) * TINT_MIX)
            o = imap[i]
            if v >= 256:
                fb[o] = r
                fb[o + 1] = g
                fb[o + 2] = b
            else:
                k = GT[v]
                ik = 255 - k
                fb[o] = (r * k + bg[o] * ik) // 255
                fb[o + 1] = (g * k + bg[o + 1] * ik) // 255
                fb[o + 2] = (b * k + bg[o + 2] * ik) // 255
        del tou[:]

    def finish_overlay(self, out, alpha_q8, box_q8, scale, blocking):
        """Composite touched marquee pixels + optional backdrop directly onto `out` (no fb write)."""
        tou = self.touched
        if not tou:
            return
        if self.theme == "neon":
            self._neon_flicker()
        pmap = self.pmap
        cov = self.cov
        vw, vh = self.VW, self.VH
        alert = self.cur_alert
        eff_blk = "box" if alert and blocking == "none" else blocking
        if eff_blk != "none" and box_q8 < 256:
            k = 256 - ((256 - box_q8) * alpha_q8 >> 8)
            ov_dim = out.ov_dim
            if eff_blk == "box":
                st = self.style
                if st in ("ticker", "wave", "diagonal", "drum"):
                    if st == "drum":
                        _, ya, yb, _ = self._drum_geo()
                    else:
                        d = self.amp + self.reserve + 1
                        ya = self.lane_y - d
                        yb = self.lane_y + self.font.cell + d
                    ya = max(0, ya)
                    yb = min(vh, yb)
                    xa, xb = self.cx0, self.cx1
                else:
                    xa, xb, ya, yb = vw, -1, vh, -1
                    for i in tou:
                        vy = i // vw
                        vx = i - vy * vw
                        if vx < xa:
                            xa = vx
                        if vx > xb:
                            xb = vx
                        if vy < ya:
                            ya = vy
                        if vy > yb:
                            yb = vy
                    xa = max(0, xa - 1)
                    xb = min(vw, xb + 2)
                    ya = max(0, ya - 1)
                    yb = min(vh, yb + 2)
                for vy in range(ya, yb):
                    row = vy * vw
                    for ii in range(row + xa, row + xb):
                        if cov[ii] < 256:
                            ov_dim(pmap[ii], k)
            elif eff_blk == "shadow":
                mark = self._sh_mark
                last = vw * vh
                gen = self._sh_gen + 1
                if gen > 255:
                    for j in range(last):
                        mark[j] = 0
                    gen = 1
                self._sh_gen = gen
                vw1 = vw - 1
                for i in tou:
                    nn = i - vw
                    if nn >= 0 and not cov[nn] and mark[nn] != gen:
                        mark[nn] = gen
                        ov_dim(pmap[nn], k)
                    nn = i + vw
                    if nn < last and not cov[nn] and mark[nn] != gen:
                        mark[nn] = gen
                        ov_dim(pmap[nn], k)
                    vx = i % vw
                    if vx and not cov[i - 1] and mark[i - 1] != gen:
                        mark[i - 1] = gen
                        ov_dim(pmap[i - 1], k)
                    if vx < vw1 and not cov[i + 1] and mark[i + 1] != gen:
                        mark[i + 1] = gen
                        ov_dim(pmap[i + 1], k)

        sc = scale * alpha_q8 / 256.0
        mode = 0 if alert else self.cmode
        fc = ALERT_RGB if alert else self.fc
        fc2 = ALERT_RGB if alert else self.fc2
        pr, pg, pb = self.pr, self.pg, self.pb
        tag, atr = self.tag, self.atr
        rgb = glyphs.ICON_RGB
        ov_rgb = out.ov_rgb
        ov_set = out.ov_set
        ov_blend = out.ov_blend
        p0 = ov_rgb(fc, sc)
        p1 = p0 if fc2 == fc else ov_rgb(fc2, sc)
        cache = None
        for i in tou:
            v = cov[i]
            cov[i] = 0
            at = atr[i]
            tn = at & 0x3F
            if mode == 0 and not tn:
                rr, gg, bb = p1 if (at & 0x40) else p0
            else:
                if cache is None:
                    cache = self._ov_cache
                    cache.clear()
                if mode == 0:
                    r, g, b = fc2 if (at & 0x40) else fc
                elif mode == 1:
                    r, g, b = pr[i], pg[i], pb[i]
                else:
                    h = tag[i]
                    r, g, b = HR[h], HG[h], HB[h]
                if tn:
                    tc = rgb[tn - 1]
                    r = int(r + (tc[0] - r) * TINT_MIX)
                    g = int(g + (tc[1] - g) * TINT_MIX)
                    b = int(b + (tc[2] - b) * TINT_MIX)
                ck = (r << 16) | (g << 8) | b
                c_pwm = cache.get(ck)
                if c_pwm is None:
                    c_pwm = ov_rgb((r, g, b), sc)
                    cache[ck] = c_pwm
                rr, gg, bb = c_pwm
            px = pmap[i]
            if v >= 256:
                ov_set(px, rr, gg, bb)
            else:
                ov_blend(px, rr, gg, bb, v)
        del tou[:]

    # ---- item preparation ----------------------------------------------------------------------------------------
    def clear_cells(self):
        self.ncells = 0
        self.W = 0

    def add_text(self, text, alt=False):
        """Render `text` after what is in the buffer. Returns the columns it took."""
        buf, attr, cells = self.buf, self.attr, self.cells
        x0 = self.W
        x, nci = glyphs.render(text, self.font, buf, attr, cells, x0, self.ncells)
        if alt:
            for c in range(x0, x):
                attr[c] |= 0x40
        self.W = x
        self.ncells = nci
        if x + 2 < BUF_COLS:
            buf[x] = 0
            buf[x + 1] = 0
            attr[x] = 0
            attr[x + 1] = 0
        return x - x0

    def pad(self, n):
        """n blank columns (a zero-width cell, so the vertical sign leaves a gap too)."""
        buf, attr = self.buf, self.attr
        x = self.W
        if x + n + 4 >= BUF_COLS or self.ncells >= MAX_CELLS - 1:
            return
        for c in range(x, x + n):
            buf[c] = 0
            attr[c] = 0
        self.cells[2 * self.ncells] = x
        self.cells[2 * self.ncells + 1] = 0
        self.ncells += 1
        self.W = x + n

    def set_colors(self, alert):
        self.cur_alert = alert
        self.cur_bg = self.bga if alert else self.bg

    def prep_run(self, first):
        """Fill the buffer for the next item(s). Returns the run descriptor, or None for nothing to show."""
        cfg = self.cfg
        pl = self.playlist
        style = self.style
        kind, text = first
        text = item_text(kind, text, cfg)
        self.clear_cells()
        self.run_kind = kind
        alert = kind == "alert"
        self.set_colors(alert)
        if style in ("cards", "departure"):
            return self._prep_pages(text)
        lane = self.cx1 - self.cx0 if style != "stacked" else self.cy1 - self.cy0
        self.add_text(text, False)
        self.extent = self._extent()
        fits = self.extent <= lane and self.hold_ms > 0
        if not fits and not alert:
            # chain further items that scroll anyway, so the ticker has no dead air between them
            sep = glyphs.atoms("{dot}")
            alt = False
            for _ in range(3):
                if self.W > 700:
                    break
                k2, t2 = pl.next()
                if k2 == "alert":
                    pl.unget()
                    break
                t2 = item_text(k2, t2, cfg)
                if not t2 or glyphs.measure(t2, self.font) <= lane and self.hold_ms > 0 or self.W + len(t2) * 12 > MAX_RUN_COLS:
                    pl.unget()
                    break
                alt = not alt
                self.pad(self.font.wgap)
                self.add_text(sep, False)
                self.pad(self.font.wgap)
                self.add_text(t2, alt)
            self.extent = self._extent()
        return True

    def _extent(self):
        if self.style != "stacked":
            return self.W
        return self._stack_layout()

    def _ink(self, c0, c1):
        """(top, bottom) lit rows of buffer columns c0..c1-1, or None when they are blank."""
        m = 0
        buf = self.buf
        for c in range(c0, c1):
            m |= buf[c]
        if not m:
            return None
        top = 0
        while not (m >> top) & 1:
            top += 1
        bot = top
        while m >> (bot + 1):
            bot += 1
        return top, bot

    def _stack_layout(self):
        """Top offset of every glyph in the vertical sign; returns the total height. Glyphs are packed by their lit
        rows, one blank row apart; a space is a blank glyph as tall as a capital (plus the gap)."""
        f = self.font
        cells = self.cells
        ys = self.ys = []
        y = 0             # first free row (the blank row after the previous glyph is already counted)
        started = False
        for g in range(self.ncells):
            c0, w = cells[2 * g], cells[2 * g + 1]
            ink = self._ink(c0, c0 + w) if w else None
            if ink is None:
                ys.append(y)
                if started:
                    y += f.cap + f.gap
                continue
            ys.append(y - ink[0])
            y += ink[1] - ink[0] + 1 + f.gap
            started = True
        return max(0, y - f.gap)

    def _prep_pages(self, text):
        f = self.font
        width = self.cx1 - self.cx0
        cards = self.style == "cards"
        lines = glyphs.wrap(text, f, width, keep_words=cards and self.card_pan)
        self.lines = []
        x = 0
        for ln in lines:
            c0 = x
            ci0 = self.ncells
            x, nci = glyphs.render(ln, f, self.buf, self.attr, self.cells, x, self.ncells)
            self.ncells = nci
            self.lines.append((c0, x - c0, ci0, nci))
            if x + 2 < BUF_COLS:
                x += 2
        self.W = x
        # pages of lines packed by their lit rows, one blank row apart: (c0, width, ci0, ci1, y of the cell top)
        avail = self.cy1 - self.cy0
        pages, heights, col_lines = [], [], []
        page, h, cy = [], 0, 0
        for (c0, wl, ci0, ci1) in self.lines:
            ink = self._ink(c0, c0 + wl) or (0, f.cap - 1)
            ih = ink[1] - ink[0] + 1
            col_lines.append((c0, wl, ci0, ci1, cy, ih, cy - ink[0]))
            cy += ih + 1
            need = h + 1 + ih if page else ih
            if page and need > avail:
                pages.append(page)
                heights.append(h)
                page, h, need = [], 0, ih
            page.append((c0, wl, ci0, ci1, need - ih - ink[0]))
            h = need
        if page:
            pages.append(page)
            heights.append(h)
        self.pages = pages
        self.page_h = heights
        self.page_chars = [sum(l[3] - l[2] for l in pg) for pg in self.pages]
        self.page_over = [max([0] + [l[1] - width for l in pg]) for pg in self.pages]
        self.col_lines = col_lines
        self.total_h = max(0, cy - 1)
        self.stops = None
        if cards and self.card_step < 100 and self.total_h > avail and len(col_lines) > 1:
            stops = []
            si = 0
            prev_ei = 0
            n = len(col_lines)
            while si < n:
                sy = col_lines[si][4]
                ei = si + 1
                while ei < n and col_lines[ei][4] + col_lines[ei][5] - sy <= avail:
                    ei += 1
                new_ch = sum(col_lines[j][3] - col_lines[j][2] for j in range(max(si, prev_ei), ei))
                ov = max([0] + [col_lines[j][1] - width for j in range(si, ei)])
                stops.append((sy, si, ei, new_ch, ov))
                if ei >= n:
                    break
                adv = max(1, ((ei - si) * self.card_step) // 100)
                nsi = min(n - 1, si + adv)
                end_y = col_lines[-1][4] + col_lines[-1][5]
                if end_y - col_lines[nsi][4] <= avail:
                    while nsi - 1 > si and end_y - col_lines[nsi - 1][4] <= avail:
                        nsi -= 1
                prev_ei = ei
                si = nsi
            if len(stops) > 1:
                self.stops = stops
        return True

    # ---- timelines ---------------------------------------------------------------------------------------------------
    def scroll16(self, t):
        """Scroll distance in 1/16 px after t ms: exact (smooth) or one pixel per N frames (crisp)."""
        if self.smooth:
            return (t * self.rate16) // 1000
        rate = self.rate16 / 16.0
        n = max(1, int(1000.0 / (FRAME_MS * rate) + 0.5))
        per = max(1, int(rate * FRAME_MS / 1000.0 + 0.5))
        return (t // (FRAME_MS * n)) * per * 16

    def timeline(self, t, lo, hi, extent):
        """Position (1/16 px along the axis) of the item's start; (pos16, static_ms, done)."""
        span = hi - lo
        if extent <= span and self.hold_ms > 0:
            c16 = (lo + (span - extent) // 2) * 16
            in_ms = 600
            out_ms = 600
            if t < in_ms:
                s16 = hi * 16
                pos = s16 + (c16 - s16) * _ease(t / float(in_ms))
                static = 0
            elif t < in_ms + self.hold_ms:
                pos = c16
                static = in_ms + self.hold_ms - t
            elif t < in_ms + self.hold_ms + out_ms:
                e16 = (lo - extent) * 16
                pos = c16 + (e16 - c16) * _ease((t - in_ms - self.hold_ms) / float(out_ms))
                static = 0
            else:
                return 0, 0, True
            pos = int(pos)
        else:
            pos = hi * 16 - self.scroll16(t)
            static = 0
            if pos <= (lo - extent) * 16 - 16:
                return 0, 0, True
        if not self.smooth:
            pos = (pos + 8) & ~15
        return pos, static, False

    # ---- per-style drawing ---------------------------------------------------------------------------------------
    def draw(self, t, now):
        """Draw the frame for t ms into the run. Returns (done, static_ms)."""
        st = self.style
        if st == "cards" or st == "departure":
            return self._draw_pages(t, now, st == "departure")
        if st == "stacked":
            return self._draw_stacked(t, now)
        if st == "drum":
            # the timeline runs over the text visible on the drum's face (source columns), not screen columns
            span = self._drum_geo()[0]
            pos, static, done = self.timeline(t, 0, span, self.extent)
        else:
            pos, static, done = self.timeline(t, self.cx0, self.cx1, self.extent)
        if done:
            return True, 0
        if st == "wave":
            self._draw_wave(pos, now)
            static = 0
        elif st == "drum":
            self._draw_drum(pos, now)
            return False, static
        elif st == "diagonal":
            self._draw_diag(pos)
        else:
            self._draw_lane(pos, now)
        return False, static

    def _tg(self, c, now):
        return ((c * 3) // 2 + now // 70) & 63

    def _clear_band(self, xa, xb, ya=None, yb=None):
        """Black out the lane (its font cell plus a row above and below) over canvas columns xa..xb-1.

        The keep-out themes ring every lit pixel with one dark pixel; along the top and bottom of a line of text that
        ring is ragged (the background shows wherever a glyph has a gap in its first or last row), and the specks
        scroll with the text. A solid band behind the run keeps the edges clean."""
        if self.overlay or not (self.keepout or self.cur_alert):
            return
        xa = max(xa, self.cx0)
        xb = min(xb, self.cx1)
        ya = max(0, self.lane_y - 1 if ya is None else ya)
        yb = min(self.VH, self.lane_y + self.font.cell + 1 if yb is None else yb)
        if xa >= xb or ya >= yb:
            return
        fb, imap, vw, z = self.fb, self.imap, self.VW, self.zline
        if self.upright:            # a canvas row is a run of framebuffer pixels
            n = (xb - xa) * 3
            for y in range(ya, yb):
                o = imap[y * vw + xa]
                fb[o:o + n] = z[:n]
        else:                       # a canvas column is (rotated): left runs forwards, right backwards
            n = (yb - ya) * 3
            for x in range(xa, xb):
                a = imap[ya * vw + x]
                b = imap[(yb - 1) * vw + x]
                o = a if a < b else b
                fb[o:o + n] = z[:n]

    def _draw_lane(self, pos, now):
        buf, attr = self.buf, self.attr
        xi0 = pos >> 4
        fx = pos & 15
        W = self.W
        c0 = max(0, self.cx0 - xi0 - 1)
        c1 = min(W, self.cx1 - xi0 + 1)
        y0 = self.lane_y
        put = self.put
        hue = self.hue
        self._clear_band(xi0 - 1, xi0 + W + 2)
        for c in range(c0, c1):
            m = buf[c]
            if m:
                put(m, xi0 + c, fx, y0, 0, 16, self._tg(c, now) if hue else 0, attr[c])

    def _draw_wave(self, pos, now):
        buf, attr = self.buf, self.attr
        xi0 = pos >> 4
        fx = pos & 15
        W = self.W
        c0 = max(0, self.cx0 - xi0 - 1)
        c1 = min(W, self.cx1 - xi0 + 1)
        amp16 = self.amp * 16
        ph = now * 0.0038
        put = self.put
        hue = self.hue
        sin = math.sin
        smooth = self.smooth
        for c in range(c0, c1):
            m = buf[c]
            if m:
                yo = int(amp16 * sin((xi0 + c) * 0.2 + ph))
                if not smooth:
                    yo = (yo + 8) & ~15
                put(m, xi0 + c, fx, self.lane_y + (yo >> 4), yo & 15, 16, self._tg(c, now) if hue else 0, attr[c])

    def _drum_geo(self):
        """The drum as seen from the front, per screen column: (span, ya, yb, cols) where span = source columns visible
        across the face, ya..yb = rows it can light, cols = [(x, du, sh, y0, rows)]: du = source column offset from the
        one facing the viewer, sh = shade 0..16, rows = source row for each lit row from y0 (-1 = none).

        A screen column at distance d from the middle sees the drum at angle th = asin(d / R); the text there is
        arc length R*th along the surface (scaled by DRUM_MAG, so the front is magnified and the sides squeezed) and
        its height follows the perspective: DRUM_MAG at the front, about half that at the very edge."""
        f = self.font
        key = (f.name, self.cx0, self.cx1, self.cy0, self.cy1, self.lane_y, self.drum_mag)
        if self._drum is not None and self._drum[0] == key:
            return self._drum[1]
        half = (self.cx1 - self.cx0) / 2.0
        cxf = (self.cx0 + self.cx1) / 2.0
        R = (half - 0.5) / math.sin(DRUM_ARC)        # the outermost column centres sit DRUM_ARC round the drum
        mag = min(self.drum_mag, max(1.0, (self.cy1 - self.cy0 - 2) / float(f.cell)))
        cap2 = f.cap / 2.0
        ycen = self.lane_y + cap2                    # the middle of a capital stays on this row
        cols = []
        ya, yb = 9999, -9999
        umax = 0.0

        def arc(d):
            return R * math.asin(max(-1.0, min(1.0, d / R))) / mag

        for x in range(self.cx0, self.cx1):
            d = x + 0.5 - cxf
            th = math.asin(max(-1.0, min(1.0, d / R)))
            cs = math.cos(th)
            du = (arc(d - 0.5), arc(d + 0.5))         # the stretch of text this column covers
            umax = max(umax, abs(du[0]), abs(du[1]))
            s = mag * (0.2 + 0.8 * cs)                # vertical scale here (perspective: the front is nearest)
            sh = int(16 * (0.25 + 0.75 * cs) + 0.5)
            top = int(math.floor(ycen - cap2 * s))
            bot = int(math.ceil(ycen + (f.cell - cap2) * s))
            rows = []
            for y in range(top, bot):
                r = int(math.floor((y + 0.5 - ycen) / s + cap2))
                rows.append(r if 0 <= r < f.cell else -1)
            cols.append((x, du, sh, top, tuple(rows)))
            ya = min(ya, top)
            yb = max(yb, bot)
        geo = (int(2 * umax) + 3, ya - 1, yb + 1, cols)
        self._drum = (key, geo)
        return geo

    def _draw_drum(self, pos, now):
        buf, attr = self.buf, self.attr
        W = self.W
        span, ya, yb, cols = self._drum_geo()
        ctr = span / 2.0 - pos / 16.0               # source column facing the viewer
        put = self.put
        hue = self.hue
        floor = math.floor
        xa, xb = 9999, -9999
        # crisp sampling (blending a magnified texture smears the 1 px letter gaps): a column shows the text column
        # under its middle, or, where the side of the drum squeezes several into it, all of them OR-ed together
        for (x, du, sh, y0, rows) in cols:
            ul = ctr + du[0]
            ur = ctr + du[1]
            c0 = int(floor(ul + 0.5))
            c1 = int(floor(ur + 0.5))
            if c1 <= c0:
                c0 = int(floor((ul + ur) / 2.0))
                c1 = c0 + 1
            m = 0
            cc = -1
            for c in range(max(0, c0), min(W, c1)):
                if buf[c]:
                    m |= buf[c]
                    if cc < 0:
                        cc = c
            if not m:
                continue
            om = 0
            k = 0
            for r in rows:
                if r >= 0 and (m >> r) & 1:
                    om |= 1 << k
                k += 1
            if om:
                put(om, x, 0, y0, 0, sh, self._tg(cc, now) if hue else 0, attr[cc])
                xa = x
        if xa != 9999:          # the drum's face is one dark band while any text is on it
            self._clear_band(self.cx0, self.cx1, ya, yb)

    def _draw_diag(self, pos):
        buf, attr, cells = self.buf, self.attr, self.cells
        xi0 = pos >> 4
        fx = pos & 15
        cx0, cx1 = self.cx0, self.cx1
        mid = (cx0 + cx1) / 2.0
        slope = self.diag_slope
        put = self.put
        y_base = self.lane_y
        for g in range(self.ncells):
            c0 = cells[2 * g]
            w = cells[2 * g + 1]
            if not w:
                continue
            xs = xi0 + c0
            if xs > cx1 or xs + w < cx0 - 1:
                continue
            xc = xs + w / 2.0
            dy = int(round(slope * (xc - mid)))
            for c in range(c0, c0 + w):
                m = buf[c]
                if m:
                    put(m, xi0 + c, fx, y_base + dy, 0, 16, 0, attr[c])

    def _draw_stacked(self, t, now):
        axis_lo, axis_hi = self.cy0, self.cy1
        pos, static, done = self.timeline(t, axis_lo, axis_hi, self.extent)
        if done:
            return True, 0
        yi0 = pos >> 4
        fy = pos & 15
        buf, attr, cells = self.buf, self.attr, self.cells
        ys = self.ys
        put = self.put
        f = self.font
        col_w = min(self.cx1 - self.cx0, max(3, f.space + 1))
        pad = 1 if self.overlay else 0
        if self.align == "left":
            cxm = self.cx0 + pad + col_w // 2 + self.dx
        elif self.align == "right":
            cxm = self.cx1 - pad - (col_w + 1) // 2 + self.dx
        else:
            cxm = (self.cx0 + self.cx1) // 2 + self.dx
        hue = self.hue
        for g in range(self.ncells):
            w = cells[2 * g + 1]
            if not w:
                continue
            yt = yi0 + ys[g]
            if yt > axis_hi or yt + f.cell + 1 < axis_lo:
                continue
            c0 = cells[2 * g]
            xl = cxm - w // 2
            for j in range(w):
                m = buf[c0 + j]
                if m:
                    put(m, xl + j, 0, yt, fy, 16, self._tg(c0 + j, now) if hue else 0, attr[c0 + j])
        return False, static

    def _pan_ms(self, over):
        return max(400, over * 16 * 1000 // max(1, self.rate16))

    def _draw_card_line(self, c0, wl, yl, fy, pan_t, trans_u, now):
        view_w = self.cx1 - self.cx0
        buf, attr, put, hue = self.buf, self.attr, self.put, self.hue
        if not self.card_pan or wl <= view_w:
            xl = self.cx0 + (view_w - wl) // 2 + self.dx
            for c in range(c0, c0 + wl):
                m = buf[c]
                if m:
                    put(m, xl + c - c0, 0, yl, fy, 16, self._tg(c, now) if hue else 0, attr[c])
            return
        over = wl - view_w
        if trans_u is not None:
            px16 = -int(over * 16 * (1.0 - _ease(trans_u)))
        elif pan_t is None or pan_t < 550:
            px16 = 0
        else:
            pms = self._pan_ms(over)
            px16 = -over * 16 if pan_t >= 550 + pms else -int(_ease((pan_t - 550) / float(pms)) * over * 16)
        if not self.smooth:
            px16 = (px16 + 8) & ~15
        xl = self.cx0 + self.dx + (px16 >> 4)
        fx = px16 & 15
        j0 = max(0, self.cx0 - xl - 1)
        j1 = min(wl, self.cx1 - xl + 1)
        for j in range(j0, j1):
            c = c0 + j
            m = buf[c]
            if m:
                put(m, xl + j, fx, yl, fy, 16, self._tg(c, now) if hue else 0, attr[c])

    def _draw_stops(self, t, now):
        stops = self.stops
        n = len(stops)
        hold = self.hold_ms
        in_ms, step_ms, out_ms = 480, 450, 420
        tt = t
        for k in range(n):
            sy, si, ei, new_ch, ov = stops[k]
            enter = in_ms if k == 0 else step_ms
            base_h = hold if k == 0 else (hold * self.card_step) // 100
            stay = max(base_h, 700 + 55 * new_ch)
            if self.card_pan and ov > 0:
                stay = max(stay, 550 + self._pan_ms(ov) + 650)
            ex = out_ms if k == n - 1 else 0
            total = enter + stay + ex
            if tt < total:
                break
            tt -= total
        else:
            return True, 0
        ytop = self.cy0 - self.dy
        static = 0
        pan_t = None
        trans_u = None
        li0, li1 = si, ei
        if k == 0 and tt < in_ms:
            off16 = int((1.0 - _ease(tt / float(in_ms))) * (self.cy1 - ytop) * 16)
            base16 = (ytop - sy) * 16 + off16
        elif k > 0 and tt < step_ms:
            psy, psi = stops[k - 1][0], stops[k - 1][1]
            trans_u = tt / float(step_ms)
            cur_sy16 = int((psy + (sy - psy) * _ease(trans_u)) * 16)
            base16 = ytop * 16 - cur_sy16
            li0 = psi
        elif tt < enter + stay:
            base16 = (ytop - sy) * 16
            pan_t = tt - enter
            if not (self.card_pan and ov > 0):
                static = enter + stay - tt
        else:
            vis_h = self.total_h - sy
            off16 = -int(_ease((tt - enter - stay) / float(out_ms)) * (ytop + vis_h) * 16)
            base16 = (ytop - sy) * 16 + off16
            pan_t = stay
        if not self.smooth:
            base16 = (base16 + 8) & ~15
        yb = base16 >> 4
        fy = base16 & 15
        cl = self.col_lines
        fcell = self.font.cell
        for li in range(li0, li1):
            c0, wl, _ci0, _ci1, _cy, _ih, ly = cl[li]
            yl = yb + ly
            if yl > self.cy1 or yl + fcell + 1 < self.cy0:
                continue
            tu = trans_u if (trans_u is not None and li < stops[k - 1][2]) else None
            self._draw_card_line(c0, wl, yl, fy, pan_t, tu, now)
        return False, (static if not self.dynamic else 0)

    def _draw_pages(self, t, now, flip):
        if not flip and self.stops:
            return self._draw_stops(t, now)
        pages = self.pages
        if not pages:
            return True, 0
        hold = self.hold_ms
        in_ms = 1300 if flip else 480
        out_ms = 420
        tt = t
        for pi in range(len(pages)):
            chars = self.page_chars[pi]
            stay = max(hold, 700 + 55 * chars)
            if not flip and self.card_pan and self.page_over[pi] > 0:
                stay = max(stay, 550 + self._pan_ms(self.page_over[pi]) + 650)
            if flip:
                in_ms = min(1200, 220 + 38 * chars)
            total = in_ms + stay + out_ms
            if tt < total:
                break
            tt -= total
        else:
            return True, 0
        lines = pages[pi]
        f = self.font
        block = self.page_h[pi]
        if self.anchor == "top":
            ytop = self.cy0 + (1 if self.overlay else 0) - self.dy
        elif self.anchor == "bottom":
            ytop = self.cy1 - block - (1 if self.overlay else 0) - self.dy
        else:
            ytop = self.cy0 + max(0, ((self.cy1 - self.cy0) - block) // 2) - self.dy
        buf, attr, cells = self.buf, self.attr, self.cells
        put = self.put
        hue = self.hue
        static = 0
        off16 = 0
        pan_t = None
        has_pan = (not flip) and self.card_pan and self.page_over[pi] > 0
        if in_ms <= tt < in_ms + stay:
            pan_t = tt - in_ms
            if not has_pan:
                static = in_ms + stay - tt
        elif tt >= in_ms + stay:
            pan_t = stay
        if not flip:
            if tt < in_ms:
                off16 = int((1.0 - _ease(tt / float(in_ms))) * (self.cy1 - ytop) * 16)
            elif tt >= in_ms + stay:
                off16 = -int(_ease((tt - in_ms - stay) / float(out_ms)) * (ytop + block) * 16)
            if not self.smooth:
                off16 = (off16 + 8) & ~15
        yb = ytop + (off16 >> 4)
        fy = off16 & 15
        gidx = 0
        for (c0, wl, ci0, ci1, ly) in lines:
            yl = yb + ly
            if not flip:
                self._draw_card_line(c0, wl, yl, fy, pan_t, None, now)
                gidx += ci1 - ci0
                continue
            xl = self.cx0 + ((self.cx1 - self.cx0) - wl) // 2 + self.dx
            # departure: every character cell opens from its middle row, one after the other
            mid = f.cell // 2
            for g in range(ci0, ci1):
                w = cells[2 * g + 1]
                if not w:
                    gidx += 1
                    continue
                p = (tt - gidx * 34) / 190.0
                if tt >= in_ms + stay:
                    p = 1.0 - (tt - in_ms - stay - ((gidx * 11) % 160)) / 220.0
                gidx += 1
                if p <= 0.0:
                    continue
                if p >= 1.0:
                    win = -1
                else:
                    hh = int(p * (mid + 1))
                    win = ((1 << (2 * hh)) - 1) << (mid - hh)
                cc = cells[2 * g]
                for j in range(w):
                    m = buf[cc + j]
                    if win != -1:
                        m &= win
                    if m:
                        put(m, xl + cc + j - c0, 0, yl, 0, 16, 0, attr[cc + j])
        return False, (static if not self.dynamic else 0)

    # ---- dashboard -----------------------------------------------------------------------------------------------
    def stamp(self, text, font, x, y, tint_ok=True):
        """Draw `text` straight into fb at canvas (x, y) (top-left), colours from the theme."""
        if not text:
            return 0
        vw = self.VW
        w, _ = glyphs.render(text, font, self.dbuf, self.dattr)
        fb, imap = self.fb, self.imap
        dbuf, dattr = self.dbuf, self.dattr
        mode = self.cmode
        fc = self.fc
        rgb = glyphs.ICON_RGB
        for c in range(w):
            m = dbuf[c]
            r = 0
            while m:
                if m & 1:
                    yy = y + r
                    xx = x + c
                    if 0 <= yy < self.VH and 0 <= xx < vw:
                        i = yy * vw + xx
                        o = imap[i]
                        if mode == 1:
                            cr, cg, cb = self.pr[i], self.pg[i], self.pb[i]
                        elif mode == 2:
                            cr, cg, cb = HR[(c * 2) & 63], HG[(c * 2) & 63], HB[(c * 2) & 63]
                        else:
                            cr, cg, cb = fc
                        tn = dattr[c]
                        if tn and tint_ok:
                            tc = rgb[tn - 1]
                            cr = int(cr + (tc[0] - cr) * TINT_MIX)
                            cg = int(cg + (tc[1] - cg) * TINT_MIX)
                            cb = int(cb + (tc[2] - cb) * TINT_MIX)
                        fb[o], fb[o + 1], fb[o + 2] = cr, cg, cb
                m >>= 1
                r += 1
        return w

    def draw_dashboard(self):
        vw, vh = self.VW, self.VH
        tiny = glyphs.get("tiny")
        classic = glyphs.get("classic")
        cfg = self.cfg
        if lumitron_time.time_valid():
            t = lumitron_time.local_time()
            if cfg["clock_24h"]:
                s = "%02d:%02d" % (t[3], t[4])
            else:
                hh, mm, _ = lumitron_time.hhmm(t, True)
                s = "%s:%s" % (hh, mm)
            w = glyphs.measure(s, tiny)
            self.stamp(s, tiny, (vw - w) // 2, 1)
        st = self.status
        if vh >= 28 and st:
            icon = st.get("icon", "")
            temp = st.get("temp", "")
            lane_top = self.lane_y
            temp_y = lane_top - 9
            icon_y = temp_y - 9
            if icon in glyphs.ICON_NAMES:
                tok = "{%s}" % icon
                w = glyphs.measure(tok, classic)
                self.stamp(tok, classic, (vw - w) // 2, icon_y)
            if temp.lstrip("-").isdigit():
                tx = "%s{deg}" % temp
                f = classic if glyphs.measure(tx, classic) <= vw else tiny
                w = glyphs.measure(tx, f)
                self.stamp(tx, f, (vw - w) // 2, temp_y)


# --- feed / status ---------------------------------------------------------------------------------------------------
def poll_link(sc, now):
    link = sc.link
    if link is None:
        return False
    changed = link.poll(now)
    if link.version != sc.fver:
        sc.fver = link.version
        feed = link.items(now)
        sc.feed = [f for f in feed if f[0] != "s"]
        sc.status = {}
        for k, p, t in feed:
            if k == "s":
                sc.status = lumitron_marquee_link.parse_status(t)
                break
        return True
    return changed


async def run(ctx):
    ctx.out.hue_guard = True       # keep dim text and gradients on-hue (the shadow lift would grey weak channels)
    ctx.set_brightness(BRIGHTNESS)
    port = ctx.param("port", UDP_PORT)
    link = lumitron_marquee_link.MarqueeReceiver(port if isinstance(port, int) else UDP_PORT)
    sc = Marquee(ctx, link)
    try:
        sc.setup(read_cfg(ctx.params))
        sc.csig = None
        redo = None
        while True:
            now = ctx.now_ms()
            cfg = read_cfg(ctx.params)
            if look_sig(cfg) != sc.lsig:
                sc.setup(cfg)
            else:
                sc.cfg = cfg
            poll_link(sc, now)
            sc.csig = content_sig(cfg)
            had_feed = bool(sc.feed)
            sc.playlist.rebuild(cfg, sc.feed, lumitron_time.time_valid())
            first = redo or sc.playlist.next()
            redo = None
            sc.item_no += 1
            sc.prep_run(first)
            t0 = ctx.now_ms()
            sc.item_t = 0
            cfg_at = t0
            while True:
                now = ctx.now_ms()
                t = lumitron_run.ticks_diff(now, t0)
                sc.item_t = t
                if poll_link(sc, now) and not had_feed and sc.feed:
                    break   # first live feed items arrived: show them without waiting out a long default run
                if lumitron_run.ticks_diff(now, cfg_at) >= CFG_POLL_MS:  # live option edits, without parsing them every frame
                    cfg_at = now
                    c2 = read_cfg(ctx.params)
                    if look_sig(c2) != sc.lsig:
                        redo = first
                        break
                    if content_sig(c2) != sc.csig:
                        sc.cfg = c2
                        break
                    sc.cfg = c2
                sc.begin(now)
                done, static = sc.draw(t, now)
                if done:
                    break
                sc.finish()
                if sc.dash:
                    sc.draw_dashboard()
                await ctx.present()
                if static > STATIC_MIN_MS and not sc.dynamic and not sc.dash:
                    await ctx.hold(min(static, 400))
    finally:
        link.close()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
