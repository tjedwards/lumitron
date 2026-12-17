"""
lumitron_led.py -- The board's onboard RGB LED as a status light (Lumitron Phase 3, 3.7).

Two-layer model:
  1. Base layer (ALWAYS solid): highest-priority of
       error   red     scene crash / import error / nothing playable
       ok_pc   aqua    healthy and PC daemon contacted within ~20 s
       ok      green   healthy, standalone (no recent PC contact)
     (updating blue, solid, above all of them: OTA check/install running, protocol/OTA.md section 8)
  2. Intermittent pulses (drawn over the base as `pulse xN` = N short flashes then a pause,
     repeating every PULSE_PERIOD_MS, cycling one active state per period in priority order):
       wifi    orange x2   no WiFi connection
       time    yellow x1   no valid time yet (NTP)
       usb     amber  x3   USB power rail budget
       boot    white  x1   coordinator starting
       rolled_back magenta x2  an OTA update failed its trial and was rolled back (until dismissed)
       abi     violet x3   an OTA update needs a different MicroPython (USB reflash)
  Stopped: steady dim white (`repl`) once Ctrl-C / a USB tool stops the coordinator at the REPL.
  3. On top:
       - One-shot single white flash on command received (`cmd`) or config reload (`config`).
       - PC debug override (`led` command, with a lease).

Config (`lumitron.json`):
  "status_led": {"level": 0.1, "states": {"wifi": {"color": [255, 96, 0], "n": 2}, ...}}
  Legacy alias: "status_led_level" (0..1) if status_led.level is absent.

Hardware per board (`devices.py`): "status_led": {"pin": 21, "order": "rgb"}; None = no LED.
"""

import math

from lumitron_run import IS_MICROPYTHON, sleep_ms, ticks_add, ticks_diff, ticks_ms

if IS_MICROPYTHON:
    import machine

DEFAULT_PIN = 21
DEFAULT_ORDER = "rgb"
DEFAULT_LEVEL = 0.1            # scale applied to 0..255 state colors (0 = off)
FRAME_MS = 40                  # animation step (25 Hz); writes happen only on change
STATE_EVERY_MS = 250           # how often the coordinator's states are re-evaluated
TIMING_NS = (400, 850, 800, 450)  # WS2812 800 kHz bit timing (as neopixel.write)
BREATHE_FLOOR = 0.15           # a breathing PC override never goes fully dark
OVERRIDE_DEFAULT_S = 10        # PC override lease when the command gives no for_s

PULSE_ON_MS = 120              # duration of each short flash in a pulse xN burst
PULSE_GAP_MS = 140             # dark separator after each flash in a burst
PULSE_PERIOD_MS = 3000         # one intermittent state per period

BASE_ORDER = ("updating", "error", "ok_pc", "ok")
PULSE_ORDER = ("rolled_back", "abi", "wifi", "time", "usb", "boot")

DEFAULT_STATES = {
    "error":  {"color": (255, 0, 0)},             # red, solid
    "ok_pc":  {"color": (0, 255, 220)},           # aqua, solid
    "ok":     {"color": (0, 255, 0)},             # green, solid
    "wifi":   {"color": (255, 96, 0), "n": 2},    # orange x2
    "time":   {"color": (255, 220, 0), "n": 1},   # yellow x1
    "usb":    {"color": (255, 150, 0), "n": 3},   # amber x3
    "boot":   {"color": (255, 255, 255), "n": 1}, # white x1
    "updating":    {"color": (0, 64, 255)},            # blue, solid: OTA check/install, LEDs blank
    "rolled_back": {"color": (255, 0, 160), "n": 2},  # magenta x2: an update failed its trial
    "abi":         {"color": (150, 0, 255), "n": 3},  # violet x3: an update needs another MicroPython
    "cmd":    {"color": (255, 255, 255)},         # white, one-shot single flash
    "config": {"color": (255, 255, 255)},         # white, one-shot config flash
    "repl":   {"color": (255, 255, 255)},         # white, steady: stopped at the REPL (Ctrl-C / USB tools)
}
FLASH_MS = {"cmd": 120, "config": 250}
PC_PATTERNS = ("solid", "blink", "breathe", "flash")


def pattern_level(pat, t):
    """Brightness 0..1 of PC override pattern `pat` at `t` ms after start."""
    kind = pat[0]
    if kind == "blink":
        return 1.0 if t % pat[2] < pat[1] else 0.0
    if kind == "breathe":
        x = (t % pat[1]) / pat[1]
        return BREATHE_FLOOR + (1.0 - BREATHE_FLOOR) * (0.5 - 0.5 * math.cos(2 * math.pi * x))
    return 1.0


def pick_base(active):
    """Highest-priority solid base state among `active` names (error > ok_pc > ok)."""
    for name in BASE_ORDER:
        if name in active:
            return name
    return "ok"


def pick_pulses(active):
    """Active intermittent states in priority order (wifi > time > usb > boot)."""
    return tuple(name for name in PULSE_ORDER if name in active)


def pulse_rgb(base_color, p_color, n, phase_ms):
    """RGB color at `phase_ms` within one PULSE_PERIOD_MS for a `pulse xN` burst over `base_color`."""
    if n > 0:
        step = PULSE_ON_MS + PULSE_GAP_MS
        if phase_ms < n * step:
            return p_color if (phase_ms % step) < PULSE_ON_MS else (0, 0, 0)
    return base_color


def encode(rgb, k, order=DEFAULT_ORDER):
    """Wire bytes for colour `rgb` at brightness k. A lit channel stays >= 1 while k > 0
    so very dim colours keep their hue."""
    v = [0, 0, 0]
    if k > 0:
        for i in range(3):
            c = rgb[i]
            if c > 0:
                x = int(c * k + 0.5)
                v[i] = 1 if x < 1 else (255 if x > 255 else x)
    if order == "grb":
        return bytes((v[1], v[0], v[2]))
    return bytes(v)


def make_pattern(name, period_ms=None):
    """Pattern tuple for a PC override (name in PC_PATTERNS); flash -> ("flash", ms)."""
    if name not in PC_PATTERNS:
        raise ValueError("pattern must be one of %s" % ", ".join(PC_PATTERNS))
    if period_ms is not None:
        period_ms = int(period_ms)
        if not 50 <= period_ms <= 60000:
            raise ValueError("period_ms must be 50..60000")
    if name == "blink":
        p = period_ms or 1000
        return ("blink", p // 2, p)
    if name == "breathe":
        return ("breathe", period_ms or 3000)
    if name == "flash":
        return ("flash", period_ms or 300)
    return ("solid",)


def test_order(cfg, ms=1500):
    """Show red, green, blue on the device's status LED (see StatusLed.test_order)."""
    StatusLed(cfg).test_order(ms)


class StatusLed:
    def __init__(self, cfg):
        conf = cfg.get("status_led", {}) if "status_led" in cfg else {}
        self.enabled = conf is not None
        conf = conf or {}
        self.order = conf.get("order", DEFAULT_ORDER)
        self.level = DEFAULT_LEVEL  # config scale (0 = off)
        self.colors = {}
        self.counts = {}
        self.configure(None)
        self.base = None            # current solid base name ("error" | "ok_pc" | "ok")
        self.pulses = ()            # active intermittent state names (priority order)
        self._pulse_t0 = ticks_ms()
        self._flash = None          # [rgb, ms, until]: until is set when first shown
        self._override = None       # (rgb, pattern, until, t0)
        self.last = None            # last bytes written (desktop checks read this)
        self.writes = 0
        self._err = False
        self.pin = None
        if self.enabled and IS_MICROPYTHON:
            try:
                self.pin = machine.Pin(conf.get("pin", DEFAULT_PIN), machine.Pin.OUT, value=0)
            except Exception as e:
                print("[led] status LED unavailable: %s" % e)
                self.enabled = False

    def configure(self, states_cfg=None):
        """Reset state colors/counts to defaults and apply any config overrides."""
        self.colors = {k: v["color"] for k, v in DEFAULT_STATES.items()}
        self.counts = {k: v["n"] for k, v in DEFAULT_STATES.items() if "n" in v}
        if not isinstance(states_cfg, dict):
            return
        for name, scfg in states_cfg.items():
            if name not in DEFAULT_STATES or not isinstance(scfg, dict):
                continue
            col = scfg.get("color")
            if (isinstance(col, (list, tuple)) and len(col) == 3
                    and all(isinstance(x, int) and not isinstance(x, bool) for x in col)):
                self.colors[name] = tuple(0 if x < 0 else (255 if x > 255 else x) for x in col)
            n = scfg.get("n")
            if name in PULSE_ORDER and isinstance(n, int) and not isinstance(n, bool) and n >= 0:
                self.counts[name] = n

    # --- inputs --------------------------------------------------------------------
    def set_states(self, active, now):
        base = pick_base(active)
        pulses = tuple(p for p in pick_pulses(active) if self.counts.get(p, 0) > 0)
        if base != self.base or pulses != self.pulses:
            if pulses != self.pulses:
                self._pulse_t0 = now
            self.base = base
            self.pulses = pulses
            tag = "%s (+%s)" % (base, ",".join(pulses)) if pulses else base
            print("[led] %s" % tag)

    def flash(self, name):
        if self.enabled:  # (disabled: nothing would ever expire it)
            rgb = self.colors.get(name, (255, 255, 255))
            ms = FLASH_MS.get(name, 120)
            self._flash = [rgb, ms, None]

    def set_override(self, rgb, pattern=("solid",), for_s=OVERRIDE_DEFAULT_S, now=None):
        """PC override: rgb None clears it; a ("flash", ms) pattern is a one-shot flash."""
        if not self.enabled:
            return
        now = ticks_ms() if now is None else now
        if rgb is None:
            self._override = None
            self._flash = None
        elif pattern[0] == "flash":
            self._flash = [tuple(rgb), pattern[1], None]
        else:
            self._override = (tuple(rgb), pattern, ticks_add(now, int(for_s * 1000)), now)
        self.show(now)  # right away: the task may be in a 250 ms solid-state sleep

    def name(self, now=None):
        """What the LED shows right now: base state name, "override", or "flash" (None = no LED)."""
        if not self.enabled:
            return None
        now = ticks_ms() if now is None else now
        f = self._flash
        if f is not None and (f[2] is None or ticks_diff(now, f[2]) < 0):
            return "flash"
        if self._override is not None and ticks_diff(now, self._override[2]) < 0:
            return "override"
        return self.base

    # --- output --------------------------------------------------------------------
    def output(self, now):
        f = self._flash
        if f is not None:
            if f[2] is None:
                f[2] = ticks_add(now, f[1])  # the flash's time starts when it is first shown
            if ticks_diff(now, f[2]) < 0:
                return encode(f[0], self.level, self.order)
            self._flash = None
        o = self._override
        if o is not None:
            if ticks_diff(now, o[2]) < 0:
                return encode(o[0], self.level * pattern_level(o[1], ticks_diff(now, o[3])), self.order)
            self._override = None
        if self.base is None:
            return b"\x00\x00\x00"
        base_col = self.colors[self.base]
        pulses = self.pulses
        if pulses:
            dt = ticks_diff(now, self._pulse_t0)
            if dt < 0:
                dt = 0
            idx = (dt // PULSE_PERIOD_MS) % len(pulses)
            ph = dt % PULSE_PERIOD_MS
            pname = pulses[idx]
            rgb = pulse_rgb(base_col, self.colors[pname], self.counts.get(pname, 0), ph)
            return encode(rgb, self.level, self.order)
        return encode(base_col, self.level, self.order)

    def animating(self):
        """True while the output can change between state evaluations (pulses, flash, blink)."""
        if self._flash is not None:
            return True
        if self._override is not None:
            return self._override[1][0] != "solid"
        return bool(self.pulses)

    def show(self, now=None):
        b = self.output(ticks_ms() if now is None else now)
        if b != self.last:
            self._write(b)

    def _write(self, b):
        self.last = b
        self.writes += 1
        if self.pin is not None:
            machine.bitstream(self.pin, 0, TIMING_NS, b)

    def off(self):
        try:
            self._write(b"\x00\x00\x00")
        except Exception:
            pass

    def repl(self):
        """Steady dim white: the coordinator was stopped and the board sits at the REPL (dev/USB mode)."""
        try:
            self._write(encode(self.colors.get("repl", DEFAULT_STATES["repl"]["color"]), self.level, self.order))
        except Exception:
            pass

    def test_order(self, ms=1500):
        """Board check: red, green, blue for `ms` each (blocking). If red shows green,
        flip the device's "order" ("rgb" <-> "grb")."""
        import time
        for rgb in ((24, 0, 0), (0, 24, 0), (0, 0, 24)):
            self._write(encode(rgb, 1.0, self.order))
            time.sleep_ms(ms)
        self.off()

    async def run(self, states_fn):
        """Background task: states_fn(now) -> iterable of active state names."""
        if not self.enabled:
            return
        next_eval = ticks_ms()
        while True:
            now = ticks_ms()
            try:
                if ticks_diff(now, next_eval) >= 0:
                    next_eval = ticks_add(now, STATE_EVERY_MS)
                    self.set_states(states_fn(now), now)
                self.show(now)
            except Exception as e:  # the status light must never take anything down
                if not self._err:
                    self._err = True
                    print("[led] error: %s" % e)
            await sleep_ms(FRAME_MS if self.animating() else STATE_EVERY_MS)
