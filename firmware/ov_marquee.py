"""
ov_marquee.py -- Marquee overlay drawn on top of any scene (including Blank).

Configured from lumitron.json "selection": {"overlays": {"marquee": {...}}} (or per-scene
"scenes": {"<name>": {"marquee": {...}}}); all keys optional:

  message      custom text (| separates messages, {tokens} / emoji allowed, <= 200 chars)
  show_time    include time & date in the rotation (bool)                      default False
  clock_24h    24-hour time format when show_time is on (bool)                 default False
  weather      show PC weather & alerts (bool)                                 default True
  units        "auto" | "f" | "c" (used by PC)                                 default "auto"
  news         news source ("off" | "bbc" | ... | "local" | "custom")          default "off"
  style        "ticker" | "cards" | "departure" | "stacked" | "drum" |
               "wave" | "diagonal"                                             default "ticker"
  anchor       "top" | "middle" | "bottom"                                     default "bottom"
  offset       [dx, dy] nudge in pixels (+x right, +y up, -64..64)             default [0, 0]
  orientation  "upright" | "left" | "right"                                    default "upright"
  font         "auto" | "tiny" | "classic" | "bold" | "tall" | "big"           default "auto"
  theme        "amber" | "broadway" | "neon" | "matrix" | "ice" | "sunset" |
               "rainbow" | "vaporwave" | "custom"                              default "amber"
  color        [r, g, b] when theme is "custom"                                default [255, 180, 60]
  blocking     "none" | "box" | "shadow"                                       default "box"
  opacity      backdrop darkness % (0..100)                                    default 75
  brightness   text peak (0..0.98), relative to global brightness.standard     default 0.18
  smooth       sub-pixel scrolling (bool)                                      default True
  speed        scroll speed multiplier (0.25..3.0)                             default 1.0
  hold         pause when an item fits (0..10 s)                               default 3.0
  behavior     "always" | "periodic"                                           default "always"
  period_s     periodic: show every period_s seconds (1..86400)                default 300
  show_s       ... for show_s seconds (0..86400)                               default 30
  fade_ms      fade in/out time (1..60000)                                     default 600

Live weather, alerts, and news arrive over UDP 5011 ("marquee stream v1", lumitron_marquee_link)
through a coordinator-owned MarqueeReceiver so config edits and scene switches keep the feed intact.
"""

import demo_marquee
import lumitron_time
from lumitron_out import Overlay
from lumitron_run import ticks_add, ticks_diff, ticks_ms

STYLES = demo_marquee.STYLES
THEMES = demo_marquee.THEMES
ORIENTS = demo_marquee.ORIENTS
FONTS = demo_marquee.FONTS
ANCHORS = demo_marquee.ANCHORS
ALIGNS = demo_marquee.ALIGNS
BLOCKINGS = ("none", "box", "shadow")
BEHAVIORS = ("always", "periodic")
UNITS = ("auto", "f", "c")
NEWS = demo_marquee.NEWS
DEFAULT_COLOR = demo_marquee.DEFAULT_COLOR
DEFAULT_MESSAGE = demo_marquee.DEFAULT_MESSAGE

DEFAULTS = {
    "message": DEFAULT_MESSAGE,
    "show_time": False,
    "clock_24h": False,
    "weather": True,
    "units": "auto",
    "news": "off",
    "style": "ticker",
    "anchor": "bottom",
    "align": "center",
    "offset": (0, 0),
    "wave_amp": 2,
    "diag_angle": 25,
    "drum_mag": demo_marquee.DRUM_MAG,
    "card_step": 100,
    "card_pan": False,
    "orientation": "upright",
    "font": "auto",
    "theme": "amber",
    "color": DEFAULT_COLOR,
    "blocking": "box",
    "opacity": 75,
    "brightness": 0.18,
    "smooth": True,
    "speed": 1.0,
    "hold": 3.0,
    "behavior": "always",
    "period_s": 300,
    "show_s": 30,
    "fade_ms": 600,
}


def supported(cfg):
    return True


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_settings(s):
    """Strictly validate a marquee overlay settings dict. Returns error string or None."""
    if not isinstance(s, dict):
        return "marquee overlay must be an object"
    for k, mx in (("message", 200), ("location", 40), ("feed_url", 400), ("news", 32)):
        v = s.get(k)
        if v is not None and (not isinstance(v, str) or len(v) > mx):
            return "marquee.%s must be a string <= %d chars" % (k, mx)
    for k in ("show_time", "clock_24h", "weather", "smooth", "card_pan"):
        v = s.get(k)
        if v is not None and not isinstance(v, bool):
            return "marquee.%s must be a boolean" % k
    for k, allowed in (("units", UNITS), ("style", STYLES), ("anchor", ANCHORS), ("align", ALIGNS),
                       ("orientation", ORIENTS), ("font", FONTS), ("theme", THEMES),
                       ("blocking", BLOCKINGS), ("behavior", BEHAVIORS)):
        v = s.get(k)
        if v is not None and (not isinstance(v, str) or v not in allowed):
            return "marquee.%s invalid" % k
    for k, n, lo, hi in (("offset", 2, -64, 64), ("color", 3, 0, 255)):
        v = s.get(k)
        if v is not None and (not isinstance(v, (list, tuple)) or len(v) != n
                              or not all(_is_int(x) and lo <= x <= hi for x in v)):
            return "marquee.%s must be %d ints %d..%d" % (k, n, lo, hi)
    v = s.get("offsets")
    if v is not None:
        if not isinstance(v, dict) or len(v) > 48:
            return "marquee.offsets must be an object"
        for ok, ov in v.items():
            if not isinstance(ok, str) or not ok or len(ok) > 48:
                return "marquee.offsets keys must be non-empty strings"
            if ov is not None and (not isinstance(ov, (list, tuple)) or len(ov) != 2
                                   or not all(_is_int(x) and -64 <= x <= 64 for x in ov)):
                return "marquee.offsets.%s invalid" % ok
    for k, lo, hi in (("opacity", 0, 100), ("brightness", 0.0, 0.98), ("speed", 0.25, 3.0),
                      ("hold", 0.0, 10.0), ("wave_amp", 1, 5), ("diag_angle", -45, 45),
                      ("drum_mag", 1.0, 3.5), ("card_step", 25, 100), ("period_s", 1, 86400),
                      ("show_s", 0, 86400), ("fade_ms", 1, 60000)):
        v = s.get(k)
        if v is not None and (not _is_num(v) or not lo <= v <= hi):
            return "marquee.%s must be %s..%s" % (k, lo, hi)
    return None


def _num(v, default, lo, hi):
    if isinstance(v, bool):
        return default
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    if v != v:
        return default
    return lo if v < lo else (hi if v > hi else v)


class MarqueeOverlay(Overlay):
    def __init__(self, cfg, settings=None, link=None):
        raw = settings if isinstance(settings, dict) else {}
        self.name = "marquee"
        self.cols = cfg["cols"]
        self.rows = cfg["rows"]
        self.visible = True
        self.link = link
        self._apply_ov_opts(raw)
        if self.link is not None:
            self.link.configure(self._news_src, self._feed_url)
        self.mcfg = demo_marquee.read_cfg(raw, default_show_time=False, default_anchor="bottom")
        self.sc = demo_marquee.Marquee(None, link, overlay=True, cols=self.cols, rows=self.rows)
        self.sc.setup(self.mcfg)
        self.anchor = self.sc.anchor
        self.style = self.sc.style

        now = ticks_ms()
        self.t0 = now
        self._item_t0 = None
        self._cur_first = None
        self._last_alpha = -1
        self._static_until = 0
        self._had_feed = False
        self._need_next = True
        self._csig = demo_marquee.content_sig(self.mcfg)
        self._pl_dirty = True
        self._pl_fver = None
        self._pl_tv = None
        self._pl_feed = None

    def _apply_ov_opts(self, raw):
        self._news_src = raw.get("news", "off")
        self._feed_url = raw.get("feed_url", "")
        bv = raw.get("blocking")
        self.blocking = bv if bv in BLOCKINGS else DEFAULTS["blocking"]
        self.opacity = _num(raw.get("opacity", DEFAULTS["opacity"]), DEFAULTS["opacity"], 0, 100)
        self.box_q8 = int((100 - self.opacity) * 256 // 100)
        self.scale = _num(raw.get("brightness", DEFAULTS["brightness"]), DEFAULTS["brightness"], 0.0, 0.98)

        self.periodic = raw.get("behavior", DEFAULTS["behavior"]) == "periodic"
        self.period_ms = int(_num(raw.get("period_s", DEFAULTS["period_s"]), DEFAULTS["period_s"], 1, 86400) * 1000)
        self.show_ms = int(_num(raw.get("show_s", DEFAULTS["show_s"]), DEFAULTS["show_s"], 0, 86400) * 1000)
        if self.show_ms > self.period_ms:
            self.show_ms = self.period_ms
        self.fade_ms = int(_num(raw.get("fade_ms", DEFAULTS["fade_ms"]), DEFAULTS["fade_ms"], 1, 60000))
        if self.fade_ms * 2 > self.show_ms and self.show_ms > 0:
            self.fade_ms = max(1, self.show_ms // 2)

    def update(self, settings):
        """Apply new settings in place, preserving feed, playlist index, and scroll position."""
        raw = settings if isinstance(settings, dict) else {}
        self._apply_ov_opts(raw)
        if self.link is not None:
            self.link.configure(self._news_src, self._feed_url)
        new_cfg = demo_marquee.read_cfg(raw, default_show_time=False, default_anchor="bottom")
        sc = self.sc
        old_cfg = self.mcfg
        old_rate = sc.rate16
        old_geo = (sc.style, old_cfg["orient"], sc.font.name, old_cfg["card_step"], old_cfg["card_pan"])
        self.mcfg = new_cfg
        now = ticks_ms()
        if demo_marquee.look_sig(new_cfg) != sc.lsig:
            sc.setup(new_cfg)
            self.anchor = sc.anchor
            self.style = sc.style
            if self._item_t0 is not None and old_rate > 0 and sc.rate16 > 0 and sc.rate16 != old_rate:
                el = ticks_diff(now, self._item_t0)
                if el > 0:
                    self._item_t0 = ticks_add(now, -(el * old_rate // sc.rate16))
            if (sc.style, new_cfg["orient"], sc.font.name, new_cfg["card_step"], new_cfg["card_pan"]) != old_geo and self._cur_first is not None:
                sc.prep_run(self._cur_first)
            self._static_until = 0
        else:
            sc.cfg = new_cfg
        csig = demo_marquee.content_sig(new_cfg)
        if csig != self._csig:
            self._csig = csig
            tv = lumitron_time.time_valid()
            sc.playlist.rebuild(new_cfg, sc.feed, tv)
            self._pl_dirty = False
            self._pl_fver = sc.fver
            self._pl_tv = tv
            self._pl_feed = sc.feed

    def _alpha(self, now):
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

    def frame_ms(self):
        now = ticks_ms()
        a = self._alpha(now)
        if a <= 0:
            return None
        if a < 256 or self._need_next or self.sc.dynamic:
            return demo_marquee.FRAME_MS
        if self._static_until and ticks_diff(self._static_until, now) > demo_marquee.STATIC_MIN_MS:
            return None
        return demo_marquee.FRAME_MS

    def changed(self):
        now = ticks_ms()
        if self.link is not None and demo_marquee.poll_link(self.sc, now):
            if not self._had_feed and self.sc.feed:
                self._need_next = True
            return True
        a = self._alpha(now)
        if a != self._last_alpha:
            return True
        if a == 0:
            return False
        if self._need_next or self.sc.dynamic:
            return True
        if self._static_until and ticks_diff(self._static_until, now) > demo_marquee.STATIC_MIN_MS:
            return False
        return True

    def _start_item(self, now):
        sc = self.sc
        demo_marquee.poll_link(sc, now)
        self._had_feed = bool(sc.feed)
        tv = lumitron_time.time_valid()
        if self._pl_dirty or sc.fver != self._pl_fver or tv != self._pl_tv or sc.feed is not self._pl_feed:
            sc.playlist.rebuild(self.mcfg, sc.feed, tv)
            self._pl_dirty = False
            self._pl_fver = sc.fver
            self._pl_tv = tv
            self._pl_feed = sc.feed
        first = sc.playlist.next()
        self._cur_first = first
        sc.item_no += 1
        sc.prep_run(first)
        self._item_t0 = now
        self._need_next = False
        self._static_until = 0

    def draw(self, out):
        now = ticks_ms()
        if self.link is not None:
            self.link.configure(self._news_src, self._feed_url)
            if demo_marquee.poll_link(self.sc, now) and not self._had_feed and self.sc.feed:
                self._need_next = True
        a = self._alpha(now)
        self._last_alpha = a
        if a <= 0:
            return
        if self._need_next or self._item_t0 is None:
            self._start_item(now)
        sc = self.sc
        t = ticks_diff(now, self._item_t0)
        if t < 0:
            t = 0
            self._item_t0 = now
        sc.item_t = t
        done, static = sc.draw(t, now)
        if done:
            # Clear any partial touched pixels and immediately start the next item
            for i in sc.touched:
                sc.cov[i] = 0
            del sc.touched[:]
            self._start_item(now)
            sc.item_t = 0
            done, static = sc.draw(0, now)
        if not done:
            sc.finish_overlay(out, a, self.box_q8, self.scale, self.blocking)
            self._static_until = (now + static) if (static > demo_marquee.STATIC_MIN_MS and not sc.dynamic) else 0
