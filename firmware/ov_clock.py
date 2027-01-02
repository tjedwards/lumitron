"""
ov_clock.py -- Clock overlay drawn on top of any scene (21-column panels only).

Time comes from the RTC (NTP via lumitron_net) through lumitron_time (timezone + US DST).
Configured from lumitron.json "selection": {"overlays": {"clock": {...}}} (or legacy
top-level "overlays": {"clock": {...}}); all keys optional, defaults = original look:

  layout      "row"   HH:MM in 3x5 font (17x5 strip)
              "stack" HH over MM in 4x5 font (9x11 corner widget)        default "stack"
              "large" HH over MM in 7x10 font (15x23 with 2-dot sep)
  anchor      "tl" "tr" "bl" "br" "top" "bottom" "center"                default "tr"
  offset      [dx, dy] nudge in pixels (+x right, +y up, -64..64)        default [0, 0]
  colors      {"hours": [r,g,b], "minutes": [r,g,b],
               "seconds": [r,g,b], "sep": [r,g,b]}                       default all [255, 196, 140]
  color       legacy [r, g, b] applied to all parts not set in "colors"  default [255, 196, 140]
  sep         "solid" | "blink" | "throb" (row and large layouts)        default "blink"
  colon       legacy alias for "sep" ("solid" | "blink")
  seconds     "off" | "below" | "dot" | "bar"                            default "off"
              below = 3x5 SS digits under the time (falls back to bar if it does not fit)
              dot   = 1-px dot travelling clockwise around the lit digits once per minute
              bar   = 1-px progress bar under the lit digits filling over the minute
  blocking    "none" | "box" | "shadow"                                  default "box"
              box    = darken rectangle behind the lit digits (a blank hour place is left out)
              shadow = darken the 1-px orthogonal outline around lit pixels (no corners)
  legibility  legacy alias for "blocking" ("none" | "box")
  opacity     how much box/shadow darken the scene, % (0..100)           default 70
              (relative to the scene's own output, which already includes the
              global brightness, so it needs no extra scaling)
  box_pct     legacy: how much of the scene shows through (= 100 - opacity), used
              when "opacity" is absent
  format      "12h" | "24h"                                              default "12h"
  behavior    "always" | "periodic"                                      default "always"
  period_s    periodic: show every period_s seconds (1..86400)           default 300
  show_s      ... for show_s seconds (0..86400)                          default 20
  fade_ms     fade in/out time (1..60000)                                default 600
  brightness  peak for the digits (0..0.98), relative to the global      default 0.10
              brightness.standard (effective = brightness x global, see
              Output.ov_rgb; a lit channel keeps at least PWM 1, global 0
              blanks it)

Invalid values passed to ClockOverlay.__init__ fall back to defaults (a bad file on
flash must never break the panel); validate_settings() strictly checks types and enums
for config pushes / check_config. The clock hides itself until time_valid() is True.
"""

from array import array
import math
import time as _t

import lumitron_font
import lumitron_time
from lumitron_out import IS_MICROPYTHON, Overlay

try:
    from time import ticks_diff, ticks_ms
except ImportError:
    def ticks_ms():
        return int(_t.time() * 1000)

    def ticks_diff(a, b):
        return a - b

DEFAULT_COLOR = (255, 196, 140)
LAYOUTS = ("row", "stack", "large")
ANCHORS = ("tl", "tr", "bl", "br", "top", "bottom", "center")
SEPS = ("solid", "blink", "throb")
LEGACY_COLONS = ("solid", "blink")
SECONDS_STYLES = ("off", "below", "dot", "bar")
BLOCKINGS = ("none", "box", "shadow")
LEGACY_LEGIBILITIES = ("none", "box")
FORMATS = ("12h", "24h")
BEHAVIORS = ("always", "periodic")
COLOR_PARTS = ("hours", "minutes", "seconds", "sep")
THROB_PERIOD_MS = 2000

DEFAULTS = {
    "layout": "stack",
    "anchor": "tr",
    "offset": (0, 0),
    "color": DEFAULT_COLOR,
    "colors": {
        "hours": DEFAULT_COLOR,
        "minutes": DEFAULT_COLOR,
        "seconds": DEFAULT_COLOR,
        "sep": DEFAULT_COLOR,
    },
    "sep": "blink",
    "colon": "blink",
    "seconds": "off",
    "blocking": "box",
    "legibility": "box",
    "opacity": 70,
    "format": "12h",
    "behavior": "always",
    "period_s": 300,
    "show_s": 20,
    "fade_ms": 600,
    "brightness": 0.10,
}
MIN_COLS = 20  # overlays are for the 21-column panels only


def supported(cfg):
    return cfg["cols"] >= MIN_COLS


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_rgb(v, label):
    if (not isinstance(v, (list, tuple)) or len(v) != 3
            or not all(_is_int(x) and 0 <= x <= 255 for x in v)):
        return "%s must be [r, g, b] integers 0..255" % label
    return None


def validate_settings(settings):
    """Strictly validate a clock overlay settings dict. Returns error string or None."""
    if not isinstance(settings, dict):
        return "clock overlay must be an object"
    v = settings.get("layout")
    if v is not None and (not isinstance(v, str) or v not in LAYOUTS):
        return "clock.layout must be one of %s" % ", ".join(LAYOUTS)
    v = settings.get("anchor")
    if v is not None and (not isinstance(v, str) or v not in ANCHORS):
        return "clock.anchor must be one of %s" % ", ".join(ANCHORS)
    v = settings.get("offset")
    if v is not None:
        if (not isinstance(v, (list, tuple)) or len(v) != 2
                or not all(_is_int(x) and -64 <= x <= 64 for x in v)):
            return "clock.offset must be [dx, dy] integers -64..64"
    v = settings.get("offsets")
    if v is not None:
        if not isinstance(v, dict) or len(v) > 32:
            return "clock.offsets must be an object"
        for ok, ov in v.items():
            if not isinstance(ok, str) or not ok or len(ok) > 32:
                return "clock.offsets keys must be non-empty strings"
            if ov is not None and (not isinstance(ov, (list, tuple)) or len(ov) != 2
                                   or not all(_is_int(x) and -64 <= x <= 64 for x in ov)):
                return "clock.offsets.%s must be [dx, dy] integers -64..64" % ok
    v = settings.get("color")
    if v is not None:
        err = _check_rgb(v, "clock.color")
        if err:
            return err
    v = settings.get("colors")
    if v is not None:
        if not isinstance(v, dict):
            return "clock.colors must be an object"
        for part, rgb in v.items():
            if part not in COLOR_PARTS:
                return "clock.colors: unknown key '%s'" % part
            if rgb is not None:
                err = _check_rgb(rgb, "clock.colors.%s" % part)
                if err:
                    return err
    v = settings.get("sep")
    if v is not None and (not isinstance(v, str) or v not in SEPS):
        return "clock.sep must be one of %s" % ", ".join(SEPS)
    v = settings.get("colon")
    if v is not None and (not isinstance(v, str) or v not in LEGACY_COLONS):
        return "clock.colon must be one of %s" % ", ".join(LEGACY_COLONS)
    v = settings.get("seconds")
    if v is not None and (not isinstance(v, str) or v not in SECONDS_STYLES):
        return "clock.seconds must be one of %s" % ", ".join(SECONDS_STYLES)
    v = settings.get("blocking")
    if v is not None and (not isinstance(v, str) or v not in BLOCKINGS):
        return "clock.blocking must be one of %s" % ", ".join(BLOCKINGS)
    v = settings.get("legibility")
    if v is not None and (not isinstance(v, str) or v not in LEGACY_LEGIBILITIES):
        return "clock.legibility must be one of %s" % ", ".join(LEGACY_LEGIBILITIES)
    v = settings.get("opacity")
    if v is not None and (not _is_num(v) or not 0 <= v <= 100):
        return "clock.opacity must be 0..100"
    v = settings.get("box_pct")
    if v is not None and (not _is_num(v) or not 0 <= v <= 100):
        return "clock.box_pct must be 0..100"
    v = settings.get("format")
    if v is not None and (not isinstance(v, str) or v not in FORMATS):
        return "clock.format must be 12h or 24h"
    v = settings.get("behavior")
    if v is not None and (not isinstance(v, str) or v not in BEHAVIORS):
        return "clock.behavior must be always or periodic"
    v = settings.get("period_s")
    if v is not None and (not _is_num(v) or not 1 <= v <= 86400):
        return "clock.period_s must be 1..86400"
    v = settings.get("show_s")
    if v is not None and (not _is_num(v) or not 0 <= v <= 86400):
        return "clock.show_s must be 0..86400"
    v = settings.get("fade_ms")
    if v is not None and (not _is_num(v) or not 1 <= v <= 60000):
        return "clock.fade_ms must be 1..60000"
    v = settings.get("brightness")
    if v is not None and (not _is_num(v) or not 0.0 <= v <= 0.98):
        return "clock.brightness must be 0..0.98"
    return None


def _num(v, default, lo, hi):
    if isinstance(v, bool):
        return default
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return lo if v < lo else (hi if v > hi else v)


def _ints(v, n, default, lo, hi):
    if not isinstance(v, (list, tuple)) or len(v) != n:
        return default
    out = []
    for x in v:
        if isinstance(x, bool):
            return default
        try:
            xi = int(float(x))
        except (TypeError, ValueError):
            return default
        if xi < lo:
            xi = lo
        elif xi > hi:
            xi = hi
        out.append(xi)
    return tuple(out)


def _shadow_pixels(pixels, exclude, cols, rows):
    """Row-major indices of the 1-px 4-connected (orthogonal) outline around `pixels`, minus
    `exclude`. Diagonal neighbours stay untouched, so glyph corners are not boxed in black."""
    sh = set()
    last = rows * cols
    for p in pixels:
        px = p % cols
        for np in (p - cols, p + cols):
            if 0 <= np < last and np not in exclude:
                sh.add(np)
        if px > 0 and (p - 1) not in exclude:
            sh.add(p - 1)
        if px + 1 < cols and (p + 1) not in exclude:
            sh.add(p + 1)
    return list(sh)


class ClockOverlay(Overlay):
    def __init__(self, cfg, settings=None):
        raw = settings if isinstance(settings, dict) else {}
        self.name = "clock"
        self.cols = cfg["cols"]
        self.rows = cfg["rows"]
        self.visible = True

        ly = raw.get("layout")
        self.layout = ly if ly in LAYOUTS else DEFAULTS["layout"]
        an = raw.get("anchor")
        self.anchor = an if an in ANCHORS else DEFAULTS["anchor"]
        offs = raw.get("offsets") if isinstance(raw.get("offsets"), dict) else None
        mkey = "%s:%s" % (self.layout, self.anchor)
        if offs and mkey in offs:
            raw_off = offs[mkey]
        elif not offs:
            raw_off = raw.get("offset", DEFAULTS["offset"])
        else:
            raw_off = DEFAULTS["offset"]
        self.offset = _ints(raw_off, 2, DEFAULTS["offset"], -64, 64)

        self._wide_large = self.layout == "large" and self.cols >= 28 and self.rows < 24
        if self.layout == "row":
            self.font = lumitron_font.FONT_3x5
        elif self.layout == "large":
            self.font = lumitron_font.FONT_5x9 if self._wide_large else lumitron_font.FONT_7x10
        else:
            self.font = lumitron_font.FONT_4x5

        base_col = (_ints(raw["color"], 3, DEFAULT_COLOR, 0, 255)
                    if ("color" in raw and raw["color"] is not None) else DEFAULT_COLOR)
        cmap = raw.get("colors") if isinstance(raw.get("colors"), dict) else {}
        self.col_hours = (_ints(cmap["hours"], 3, base_col, 0, 255)
                          if ("hours" in cmap and cmap["hours"] is not None) else base_col)
        self.col_mins = (_ints(cmap["minutes"], 3, base_col, 0, 255)
                         if ("minutes" in cmap and cmap["minutes"] is not None) else base_col)
        self.col_secs = (_ints(cmap["seconds"], 3, base_col, 0, 255)
                         if ("seconds" in cmap and cmap["seconds"] is not None) else base_col)
        self.col_sep = (_ints(cmap["sep"], 3, base_col, 0, 255)
                        if ("sep" in cmap and cmap["sep"] is not None) else base_col)
        self.color = self.col_hours  # legacy attribute

        sv = raw.get("sep")
        if sv is None:
            sv = raw.get("colon")
        self.sep = sv if sv in SEPS else DEFAULTS["sep"]
        self.has_sep = self.layout in ("row", "large")
        self.blink = self.has_sep and self.sep == "blink"

        sec_s = raw.get("seconds")
        self.seconds = sec_s if sec_s in SECONDS_STYLES else DEFAULTS["seconds"]

        bv = raw.get("blocking")
        if bv is None:
            bv = raw.get("legibility")
        self.blocking = bv if bv in BLOCKINGS else DEFAULTS["blocking"]
        self.box = self.blocking == "box"
        op = raw.get("opacity")
        if op is None and raw.get("box_pct") is not None:   # legacy: show-through %
            op = 100 - _num(raw["box_pct"], 100 - DEFAULTS["opacity"], 0, 100)
        self.opacity = _num(op if op is not None else DEFAULTS["opacity"], DEFAULTS["opacity"], 0, 100)
        self.box_q8 = int((100 - self.opacity) * 256 // 100)   # 256 = scene fully shows through

        self.scale = _num(raw.get("brightness", DEFAULTS["brightness"]),
                          DEFAULTS["brightness"], 0.0, 0.98)
        self.use_12h = raw.get("format", DEFAULTS["format"]) != "24h"
        self.periodic = raw.get("behavior", DEFAULTS["behavior"]) == "periodic"
        self.period_ms = int(_num(raw.get("period_s", DEFAULTS["period_s"]),
                                  DEFAULTS["period_s"], 1, 86400) * 1000)
        self.show_ms = int(_num(raw.get("show_s", DEFAULTS["show_s"]),
                                DEFAULTS["show_s"], 0, 86400) * 1000)
        if self.show_ms > self.period_ms:
            self.show_ms = self.period_ms
        self.fade_ms = int(_num(raw.get("fade_ms", DEFAULTS["fade_ms"]),
                                DEFAULTS["fade_ms"], 1, 60000))
        if self.fade_ms * 2 > self.show_ms and self.show_ms > 0:
            self.fade_ms = max(1, self.show_ms // 2)

        self.t0 = ticks_ms()
        self._time_key = None       # (hh, mm) static sprite was built for
        self._sec_key = None        # (sec_or_-1, sep_on) dynamic cache was built for
        self._eff_sec = self.seconds
        self._hours = array("H")
        self._mins = array("H")
        self._sep = array("H")
        self._secs = array("H")
        self._block = array("H")
        self._bar = []
        self._perim = []
        self._ss_x = 0
        self._ss_y = 0
        self._box_no_sep = array("H")
        self._box_with_sep = array("H")
        self._hm_set = set()
        self._hms_set = set()
        self._shadow_no_sep = array("H")
        self._shadow_with_sep = array("H")
        self._last_alpha = -1
        self._last_tick = None
        self._last_throb = -1
        self._lt_sec = -1
        self._lt_val = None

    def _local_time(self):
        if not IS_MICROPYTHON:
            return lumitron_time.local_time()
        s = int(_t.time())
        if s != self._lt_sec or self._lt_val is None:
            self._lt_sec = s
            self._lt_val = lumitron_time.local_time()
        return self._lt_val

    # --- timing ----------------------------------------------------------------
    def _alpha(self, now):
        """0..256 visibility (periodic fades)."""
        if not self.periodic:
            return 256
        ph = ticks_diff(now, self.t0) % self.period_ms
        f = self.fade_ms
        if ph >= self.show_ms:
            return 0
        if ph < f:
            return ph * 256 // f
        if ph > self.show_ms - f:
            return (self.show_ms - ph) * 256 // f
        return 256

    def _throb_level(self, now):
        ph = (ticks_diff(now, self.t0) % THROB_PERIOD_MS) / float(THROB_PERIOD_MS)
        return 0.20 + 0.80 * (0.5 - 0.5 * math.cos(ph * 6.2831853))

    def _tick(self, t):
        if self.seconds != "off" or self.blink:
            return (t[3], t[4], t[5])
        return (t[3], t[4])

    def changed(self):
        """True when a re-present is needed: new second/minute, throb step, or fading."""
        if not lumitron_time.time_valid():
            return self._last_alpha > 0
        now = ticks_ms()
        a = self._alpha(now)
        if a != self._last_alpha:
            return True
        if a == 0:
            return False
        if self.has_sep and self.sep == "throb":
            if int(self._throb_level(now) * 32) != self._last_throb:
                return True
        return self._tick(self._local_time()) != self._last_tick

    # --- sprite cache ----------------------------------------------------------
    def _build_time(self, hh, mm):
        """Rebuild minute-level geometry (hours, minutes, sep, seconds track, base blocking)."""
        cols = self.cols
        rows = self.rows
        font = self.font
        fh = lumitron_font.font_height(font)

        # A one-digit hour gets no blank place: "9:41" is laid out (and anchored, so centred
        # anchors centre it) at its own width; stack right-aligns the hours anyway
        if self.layout == "row" or self._wide_large:
            hh_s = hh
            wh = lumitron_font.text_width(font, hh_s)
            wm = lumitron_font.text_width(font, mm)
            w_time = wh + 3 + wm  # gap, 1-px colon, gap
            h_time = fh
        elif self.layout == "large":
            hh_s = hh
            wh = lumitron_font.text_width(font, hh_s)
            wm = lumitron_font.text_width(font, mm)
            w_time = wh if wh > wm else wm
            h_time = fh * 2 + 3   # 3-px vertical gap for 2-dot separator
        else:  # stack
            hh_s = hh
            wh = lumitron_font.text_width(font, hh_s)
            wm = lumitron_font.text_width(font, mm)
            w_time = wh if wh > wm else wm
            h_time = fh * 2 + 1

        # Reserve 1-px margin for box/shadow blocking or perimeter dot
        m = 1 if (self.blocking != "none" or self.seconds == "dot") else 0

        eff_sec = self.seconds
        ss_font = lumitron_font.FONT_3x5
        ss_w = 7  # two 3x5 digits + 1-px gap
        ss_h = 5
        if eff_sec == "below":
            w_cand = w_time if w_time >= ss_w else ss_w
            h_cand = h_time + 1 + ss_h
            if h_cand + 2 * m > rows or w_cand + 2 * m > cols:
                eff_sec = "bar"

        if eff_sec == "below":
            w = w_time if w_time >= ss_w else ss_w
            h = h_time + 1 + ss_h
        elif eff_sec == "bar":
            w = w_time
            h = h_time + 2  # 1-px gap + 1-px progress bar
        else:
            w = w_time
            h = h_time
        self._eff_sec = eff_sec

        anchor = self.anchor
        dx, dy = self.offset
        if anchor in ("tl", "bl"):
            x0 = m
        elif anchor in ("tr", "br"):
            x0 = cols - m - w
        else:
            x0 = (cols - w) // 2

        if anchor in ("tl", "tr", "top"):
            y_top = rows - 1 - m
        elif anchor in ("bl", "br", "bottom"):
            y_top = h - 1 + m
        else:  # center
            y_top = (rows + h) // 2 - 1

        x0 += dx
        y_top += dy
        y_bot = y_top - h + 1
        y_time_bot = y_top - h_time + 1

        if self.layout == "row" or self._wide_large:
            tx = x0 + (w - w_time) // 2
            hours = lumitron_font.text_pixels(font, hh_s, tx, y_top, cols, rows)
            sep = lumitron_font.text_pixels(font, ":", tx + wh + 1, y_top, cols, rows)
            mins = lumitron_font.text_pixels(font, mm, tx + wh + 3, y_top, cols, rows)
        elif self.layout == "large":
            hours = lumitron_font.text_pixels(font, hh_s, x0 + (w - wh) // 2, y_top, cols, rows)
            y_mm = y_top - fh - 3
            mins = lumitron_font.text_pixels(font, mm, x0 + (w - wm) // 2, y_mm, cols, rows)
            y_sep = y_mm + 2
            mid_x = x0 + w // 2
            sep = []
            if 0 <= y_sep < rows:
                for sx in (mid_x - 1, mid_x + 1):
                    if 0 <= sx < cols:
                        sep.append(y_sep * cols + sx)
        else:  # stack: right-align hours over minutes
            hours = lumitron_font.text_pixels(font, hh_s, x0 + w - wh, y_top, cols, rows)
            mins = lumitron_font.text_pixels(font, mm, x0 + w - wm, y_top - fh - 1, cols, rows)
            sep = []

        self._hours = array("H", hours)
        self._mins = array("H", mins)
        self._sep = array("H", sep)

        # the bar, the dot and the box span the digits that are lit (a font's blank columns
        # included in a glyph's advance are left out)
        vx0 = x0
        vx1 = x0 + w - 1
        if hours or mins:
            vx0 = cols
            vx1 = -1
            for p in hours + mins + sep:
                px = p % cols
                if px < vx0:
                    vx0 = px
                if px > vx1:
                    vx1 = px
        self._bar = []
        self._perim = []
        if eff_sec == "bar":
            y_bar = y_bot
            if 0 <= y_bar < rows:
                self._bar = [y_bar * cols + xx if 0 <= xx < cols else -1 for xx in range(vx0, vx1 + 1)]
            else:
                self._bar = [-1] * (vx1 - vx0 + 1)
        elif eff_sec == "dot":
            bx0 = vx0 - 1
            bx1 = vx1 + 1
            by0 = y_bot - 1
            by1 = y_top + 1
            cx_top = (bx0 + bx1) // 2
            pts = []
            for xx in range(cx_top, bx1 + 1):
                pts.append((xx, by1))
            for yy in range(by1 - 1, by0 - 1, -1):
                pts.append((bx1, yy))
            for xx in range(bx1 - 1, bx0 - 1, -1):
                pts.append((xx, by0))
            for yy in range(by0 + 1, by1 + 1):
                pts.append((bx0, yy))
            for xx in range(bx0 + 1, cx_top):
                pts.append((xx, by1))
            self._perim = [yy * cols + xx if (0 <= xx < cols and 0 <= yy < rows) else -1
                           for xx, yy in pts]
        elif eff_sec == "below":
            self._ss_y = y_time_bot - 2
            self._ss_x = (x0 + w - ss_w) if self.layout == "stack" else (x0 + (w - ss_w) // 2)

        hm_set = set(hours)
        hm_set.update(mins)
        hms_set = set(hm_set)
        hms_set.update(sep)
        self._hm_set = hm_set
        self._hms_set = hms_set
        self._box_no_sep = array("H")
        self._box_with_sep = array("H")
        self._shadow_no_sep = array("H")
        self._shadow_with_sep = array("H")
        if self.blocking == "box":
            bl, br = vx0, vx1      # the box hugs the lit digits too (plus seconds digits below)
            if eff_sec == "below":
                bl = bl if bl < self._ss_x else self._ss_x
                br = br if br > self._ss_x + ss_w - 1 else self._ss_x + ss_w - 1
            rect = []
            for yy in range(y_bot - 1, y_top + 2):
                if 0 <= yy < rows:
                    row_off = yy * cols
                    for xx in range(bl - 1, br + 2):
                        if 0 <= xx < cols:
                            rect.append(row_off + xx)
            bno = [p for p in rect if p not in hm_set]
            self._box_no_sep = array("H", bno)
            self._box_with_sep = array("H", [p for p in bno if p not in hms_set])
        elif self.blocking == "shadow":
            self._shadow_no_sep = array("H", _shadow_pixels(hm_set, hm_set, cols, rows))
            self._shadow_with_sep = array("H", _shadow_pixels(hms_set, hms_set, cols, rows))
        self._sec_key = None

    def _update_sec(self, sec, sep_on):
        """Rebuild second-level dynamic pixels (seconds indicator + blocking exclusions)."""
        eff = self._eff_sec
        cols = self.cols
        rows = self.rows
        if eff == "off":
            secs = []
        elif eff == "below":
            secs = lumitron_font.text_pixels(
                lumitron_font.FONT_3x5, "%02d" % sec, self._ss_x, self._ss_y, cols, rows
            )
        elif eff == "bar":
            bar = self._bar
            w_bar = len(bar)
            n = ((sec + 1) * w_bar) // 60
            if n < 1 and w_bar > 0:
                n = 1
            secs = [p for p in bar[:n] if p >= 0]
        elif eff == "dot":
            perim = self._perim
            p = perim[(sec * len(perim)) // 60] if perim else -1
            secs = [p] if p >= 0 else []
        else:
            secs = []
        self._secs = array("H", secs)

        if self.blocking == "none":
            self._block = array("H")
        elif self.blocking == "box":
            base = self._box_with_sep if sep_on else self._box_no_sep
            if secs:
                sset = set(secs)
                self._block = array("H", [p for p in base if p not in sset])
            else:
                self._block = base
        elif self.blocking == "shadow":
            base_sh = self._shadow_with_sep if sep_on else self._shadow_no_sep
            if secs:
                lit = (self._hms_set if sep_on else self._hm_set) | set(secs)
                sh = set(base_sh)
                sh.difference_update(secs)
                sh.update(_shadow_pixels(secs, lit, cols, rows))
                self._block = array("H", sh)
            else:
                self._block = base_sh

    # --- draw ---------------------------------------------------------------------
    def draw(self, out):
        if not lumitron_time.time_valid():
            self._last_alpha = 0
            return
        now = ticks_ms()
        a = self._alpha(now)
        self._last_alpha = a
        if a <= 0:
            return
        t = self._local_time()
        self._last_tick = self._tick(t)
        hh, mm, _ = lumitron_time.hhmm(t, self.use_12h)
        sec = t[5]
        sep_on = self.has_sep and (self.sep != "blink" or (sec % 2 == 0))

        time_key = (hh, mm)
        if time_key != self._time_key:
            self._time_key = time_key
            self._build_time(hh, mm)
        sec_key = (sec if self._eff_sec != "off" else -1, sep_on)
        if sec_key != self._sec_key:
            self._sec_key = sec_key
            self._update_sec(sec, sep_on)

        if self._block and self.box_q8 < 256:   # opacity 0: nothing to darken
            k = 256 - ((256 - self.box_q8) * a >> 8)
            out.ov_dim_px(self._block, k)

        sc = self.scale * a / 256.0
        rh, gh, bh = out.ov_rgb(self.col_hours, sc)
        out.ov_set_px(self._hours, rh, gh, bh)

        if self.col_mins == self.col_hours:
            rm, gm, bm = rh, gh, bh
        else:
            rm, gm, bm = out.ov_rgb(self.col_mins, sc)
        out.ov_set_px(self._mins, rm, gm, bm)

        if sep_on and self._sep:
            if self.sep == "throb":
                th = self._throb_level(now)
                self._last_throb = int(th * 32)
                rs, gs, bs = out.ov_rgb(self.col_sep, sc * th)
            elif self.col_sep == self.col_hours:
                rs, gs, bs = rh, gh, bh
            else:
                rs, gs, bs = out.ov_rgb(self.col_sep, sc)
            out.ov_set_px(self._sep, rs, gs, bs)

        if self._secs:
            if self.col_secs == self.col_hours:
                rc, gc, bc = rh, gh, bh
            else:
                rc, gc, bc = out.ov_rgb(self.col_secs, sc)
            out.ov_set_px(self._secs, rc, gc, bc)
