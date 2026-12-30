"""
lumitron_diag.py -- Why the panel last restarted, and how warm its chip runs.

At boot, Diag combines machine.reset_cause() with what the previous boot left in RTC memory
(the JSON shared with lumitron_coord's resume state and slotboot's crash counter: it survives
every reset but not a real power cut, and costs no flash wear):

  "why"    written just before the board resets on purpose: "heap", "update", "trial", or
           "crash <ExceptionType>" when the coordinator dies and slotboot's crash handler resets it
  "crash"  slotboot's crash counter (frozen layer): incremented by an early boot crash (the fallback
           for a crash before the coordinator could write "why"), cleared only once the app is healthy
  "crash_seen"  the counter as the last boot that reached Diag found it (0 again once slotboot clears
           it): a crash is reported only when the counter grew since, so a manual reset before the app
           turned healthy is not mistaken for another crash. A crash that ends in a rollback is not
           seen here (slotboot clears the counter for the fallback slot): the update event reports it.
  "diag"   [uptime_s, temp_c, max_c], written at boot and every SAVE_MS
  "scene"  [name, stage, from]: the scene this boot was on, written the moment it changes (note_scene):
           stage "load" (importing it), "start" (loaded, before its first frame) or "play" (showing);
           from = the scene that played before it. Cleared at boot and while an update check runs
           (no scene loaded), so a restart then reports none rather than a scene that wasn't running.

MicroPython reports a brownout as PWRON_RESET, exactly like a real power-on. RTC memory tells
them apart: a real power cut empties it, while the supply dipping just far enough to trip the
brownout detector usually leaves it intact. So a "power" reset that still finds "diag" was most
likely a brownout. The panel only reports the facts (state key `boot`, protocol/PROTOCOL.md 4.1);
the PC turns them into one log line (host lumitron_state.describe_boot).

temp_c is esp32.mcu_temperature(): the chip's own sensor in whole degrees C, ESP32-S3 and later
(not the classic ESP32), configured for -10..80 C. None off the board.
"""

try:
    import machine
except ImportError:
    machine = None
try:
    import esp32
except ImportError:
    esp32 = None

from lumitron_run import ticks_diff

SAVE_MS = 120000  # RTC write period: how stale "the last temperature before a reset" can be
SCENE_STAGES = ("load", "start", "play")

_CAUSES = (("PWRON_RESET", "power"), ("HARD_RESET", "hard"), ("WDT_RESET", "wdt"),
           ("DEEPSLEEP_RESET", "deepsleep"), ("SOFT_RESET", "soft"))


def reset_cause(m=None):
    """machine.reset_cause() as a word: power / hard / wdt / deepsleep / soft / unknown; None off the board."""
    m = machine if m is None else m
    if m is None:
        return None
    try:
        c = m.reset_cause()
    except Exception:
        return None
    for attr, name in _CAUSES:
        if getattr(m, attr, None) == c:
            return name
    return "unknown"


def read_temp(e=None):
    """Chip temperature in whole degrees C, or None (no sensor, off the board, read failed)."""
    e = esp32 if e is None else e
    fn = getattr(e, "mcu_temperature", None) if e is not None else None
    if fn is None:
        return None
    try:
        t = fn()
    except Exception:
        return None
    return t if isinstance(t, int) and not isinstance(t, bool) else None


def _int_or_none(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def boot_info(rtc, cause):
    """The state reply's `boot` object, from the RTC JSON exactly as this boot found it."""
    why = rtc.get("why")
    why = why[:32] if isinstance(why, str) and why else None
    crash = _int_or_none(rtc.get("crash")) or 0
    seen = _int_or_none(rtc.get("crash_seen")) or 0
    if why is None and cause == "hard" and crash > seen:
        why = "crash"
    d = rtc.get("diag")
    if not (isinstance(d, list) and len(d) == 3):
        d = (None, None, None)
    return {"cause": cause, "why": why, "prev_up_s": _int_or_none(d[0]),
            "prev_temp_c": _int_or_none(d[1]), "prev_max_c": _int_or_none(d[2]),
            "prev_scene": _scene_or_none(rtc.get("scene"))}


def _str_or_none(v):
    return v[:24] if isinstance(v, str) and v else None


def _scene_or_none(s):
    """The previous boot's "scene" record as {name, stage, from}, or None."""
    if not (isinstance(s, list) and len(s) == 3) or _str_or_none(s[0]) is None:
        return None
    stage = s[1] if s[1] in SCENE_STAGES else None
    return {"name": _str_or_none(s[0]), "stage": stage, "from": _str_or_none(s[2])}


class Diag:
    """Boot facts plus a running chip temperature, saved to RTC memory for the next boot to report.

    load() -> dict and save(dict) are lumitron_coord's load_resume / save_resume (save merges keys)."""

    def __init__(self, load, save, now_ms, cause=None, temp=read_temp):
        self._save = save
        self._temp = temp
        rtc = load()
        self.boot = boot_info(rtc, reset_cause() if cause is None else cause)
        self.temp_c = self.max_c = None
        self._up_s = 0    # whole seconds plus a ms remainder: stays a small int (a ms total passes 2**30 in 12 days)
        self._up_ms = 0
        self._played = None   # the last scene that reached "play" this boot (`from` of the next one)
        self._scene = None
        self._last = now_ms
        self._saved = now_ms
        self._sample()
        # This boot's own record starts now (a reset before the first tick still leaves one); "why" is spent
        save({"why": None, "diag": self._record(), "scene": None,
              "crash_seen": _int_or_none(rtc.get("crash")) or 0})

    @property
    def up_s(self):
        return self._up_s

    def _sample(self):
        t = self._temp()
        if t is not None:
            self.temp_c = t
            if self.max_c is None or t > self.max_c:
                self.max_c = t

    def _record(self):
        return [self.up_s, self.temp_c, self.max_c]

    def tick(self, now_ms):
        """Call often (the coordinator's housekeeping loop); samples and saves every SAVE_MS."""
        d = ticks_diff(now_ms, self._last)
        self._last = now_ms
        if d > 0:
            ms = self._up_ms + d
            self._up_s += ms // 1000
            self._up_ms = ms % 1000
        if ticks_diff(now_ms, self._saved) < SAVE_MS:
            return False
        self._saved = now_ms
        self._sample()
        self._save({"diag": self._record()})
        return True

    def note_scene(self, name, stage):
        """The coordinator moved `name` to `stage` (load / start / play): saved at once, so a restart
        in the middle of a switch names the scene it was loading."""
        if stage == "load":
            self._scene = [name, stage, self._played]
        elif self._scene is not None and self._scene[0] == name:
            self._scene = [name, stage, self._scene[2]]
        else:
            self._scene = [name, stage, self._played]
        if stage == "play":
            self._played = name
        self._save({"scene": self._scene})

    def clear_scene(self):
        """No scene is loaded (maintenance: OTA check/install): a restart from here on names none. The next
        scene's `from` is still the last one that played."""
        if self._scene is not None:
            self._scene = None
            self._save({"scene": None})

    def crash_cleared(self):
        """slotboot.healthy() just cleared its crash counter: the next early crash counts from 0."""
        self._save({"crash": 0, "crash_seen": 0})

    def mark_crash(self, e):
        """The coordinator is dying of `e`: slotboot's crash handler resets the board next.
        The stamped why names this crash; the counter it bumps (or clears) is no longer this boot's to track."""
        self._save({"why": "crash " + type(e).__name__, "diag": self._record(), "crash_seen": 0})

    def mark_restart(self, why):
        """Just before a deliberate machine.reset(): the next boot reports `why`."""
        self._save({"why": why, "diag": self._record()})
