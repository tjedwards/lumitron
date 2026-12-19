"""
slotboot.py -- The frozen OTA boot layer (protocol/OTA.md section 5). Installed at the board's root over USB,
NEVER updated over the air, never inside a slot. Keep it small, dependency-free and boring.

  /boot.py  -> slotboot.boot()   every start (also mpremote's raw-REPL soft reset): pick the slot, sys.path,
                                 due rollback, BOOT-button recovery
  /main.py  -> slotboot.run()    normal starts only: ABI check, trial bookkeeping + watchdog, run the app,
                                 machine.reset() on a crash (Ctrl-C returns to the REPL instead)

The app (in the slot) calls feed() from its housekeeping, and commit() once healthy.
Desktop tests point ROOT at a temp dir and replace `machine` / MPY (tests/test_ota_sim.py).
"""

import json
import os
import sys
import time

try:
    import machine
except ImportError:
    machine = None

BOOT_VERSION = 1          # manifest "min_boot" must be <= this
ROOT = "/"
SLOTS = ("a", "b")
TRIALS = 3                # boots a fresh install gets to commit
PROBATION = 2             # boots a committed slot gets after crashing early
BAD_CAP = 8
WDT_MS = 60000           # trial watchdog; the app feeds it every second (blocking DNS can take ~20 s)
WDT_OFF_MS = 0x7FFFFFFF   # the ESP32 WDT can't be stopped: re-created with this 24.8-day timeout, still fed
EARLY_CRASH_MS = 300000   # a crash sooner than this after start counts as a boot crash
CRASH_LOOP = 3            # boot crashes in a row with nothing to roll back to -> stop at the REPL
RESET_DELAY_MS = 3000     # before a crash reset: Ctrl-C (mpremote) still lands at the REPL
WINDOW_MS = 1500          # BOOT-button window after start (GPIO0 held at power-on = ROM download mode)
PRESS_MS = 100            # BOOT must stay pressed this long (debounce)
BOOT_PIN = 0
ENTRY = "lumitron_coord"  # app module when a slot's manifest names none
MPY = getattr(sys.implementation, "_mpy", None)
FEED_PREFIX = b'{"manifest":'
FEED_MID = b',"sig":"'

_wdt = None
state = None              # slot.json as loaded by boot()
_t0 = None                # when run() started the app
_settled = False          # past EARLY_CRASH_MS (latched: ticks_ms wraps after ~6 days) or reported healthy

if hasattr(time, "ticks_ms"):
    ticks_ms = time.ticks_ms
    ticks_diff = time.ticks_diff
else:
    def ticks_ms():
        return int(time.time() * 1000)

    def ticks_diff(a, b):
        return a - b


def slot_dir(s):
    return ROOT + "slot_" + s


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def manifest_of(raw):
    """The manifest dict inside signed feed bytes (no signature check: the updater did that), or None."""
    try:
        raw = raw.rstrip(b"\r\n")
        i = raw.rfind(FEED_MID)
        if not raw.startswith(FEED_PREFIX) or i < 0:
            return None
        m = json.loads(raw[len(FEED_PREFIX):i])
        return m if isinstance(m, dict) else None
    except Exception:
        return None


def slot_manifest(s):
    """Manifest of a complete slot (manifest.json is written last and must parse, with an entry), else None."""
    if s not in SLOTS:
        return None
    raw = _read(slot_dir(s) + "/manifest.json")
    m = manifest_of(raw) if raw else None
    if m is None or not isinstance(m.get("entry"), str) or not isinstance(m.get("version"), str):
        return None
    return m


def _clean(st):
    if not isinstance(st, dict) or st.get("active") not in SLOTS:
        return None
    prev = st.get("prev")
    tl = st.get("trials_left")
    bad = st.get("bad")
    ev = st.get("event")
    return {
        "active": st["active"],
        "prev": prev if prev in SLOTS and prev != st["active"] else None,
        "trials_left": tl if isinstance(tl, int) and not isinstance(tl, bool) else None,
        "bad": [v for v in bad if isinstance(v, str)][-BAD_CAP:] if isinstance(bad, list) else [],
        "event": ev if isinstance(ev, dict) else None,
        "hold": st.get("hold") is True,
    }


def load_state():
    """slot.json, sanitized; rebuilt from the slots if missing or corrupt; None = no slot layout (legacy)."""
    raw = _read(ROOT + "slot.json")
    st = None
    if raw:
        try:
            st = _clean(json.loads(raw))
        except Exception:
            st = None
    if st is None:
        best = None
        for s in SLOTS:  # the complete slot with the higher version
            m = slot_manifest(s)
            if m is not None and (best is None or _vkey(m.get("version")) > _vkey(best[1].get("version"))):
                best = (s, m)
        if best:
            other = _other(best[0])
            prev = other if slot_manifest(other) is not None else None
            return {"active": best[0], "prev": prev, "trials_left": None, "bad": [], "event": None, "hold": False}
    return st


def _other(s):
    return "b" if s == "a" else "a"


def _fallback(st):
    """The slot to fall back to: prev, else the other slot if complete and not on the bad list."""
    if st["prev"] is not None:
        return st["prev"]
    o = _other(st["active"])
    m = slot_manifest(o)
    return o if m is not None and m.get("version") not in st["bad"] else None


def _vkey(v):
    """Rough version order for picking a slot ("1.2.3" / "1.2.3-beta.4"); malformed sorts first."""
    try:
        main, _, pre = v.partition("-")
        k = [int(x) for x in main.split(".")]
        k.append(int(pre[5:]) if pre.startswith("beta.") else 10000)
        return k
    except Exception:
        return [-1]


def write_state(st):
    """Atomic: write slot.json.tmp, then rename over slot.json (LittleFS rename replaces atomically)."""
    tmp = ROOT + "slot.json.tmp"
    with open(tmp, "w") as f:
        f.write(json.dumps(st))
    os.rename(tmp, ROOT + "slot.json")


def _version(s):
    m = slot_manifest(s)
    return m.get("version") if m else None


def rollback(st, kind="rolled_back"):
    """Make prev active. The failed version goes on the capped bad list (not for a manual recovery)."""
    v = _version(st["active"])
    if kind == "rolled_back" and isinstance(v, str) and v not in st["bad"]:
        st["bad"] = (st["bad"] + [v])[-BAD_CAP:]
    st["active"], st["prev"] = st["prev"], None
    st["trials_left"] = None
    st["event"] = {"kind": kind, "version": v}
    _crashes(0)  # the slot we fall back to gets its own CRASH_LOOP tries
    return st


# --- status LED (a single WS2812 on the board), only for what happens before the app runs --------
def _led(rgb):
    if machine is None:
        return
    try:
        pin, order = 21, "rgb"
        raw = _read(ROOT + "device.json")
        sl = json.loads(raw).get("status_led", {}) if raw else {}
        if sl is None:
            return
        pin = sl.get("pin", pin)
        order = sl.get("order", order)
        b = bytes(rgb["rgb".index(c)] for c in order)
        machine.bitstream(machine.Pin(pin, machine.Pin.OUT), 0, (400, 850, 800, 450), b)
    except Exception:
        pass


def _boot_window():
    """True if BOOT (GPIO0) is pressed while the status LED shows blue."""
    if machine is None:
        return False
    try:
        pin = machine.Pin(BOOT_PIN, machine.Pin.IN, machine.Pin.PULL_UP)
        _led((0, 0, 40))
        t0 = ticks_ms()
        held = False
        down = None
        while ticks_diff(ticks_ms(), t0) < WINDOW_MS:
            if pin.value() == 0:
                down = ticks_ms() if down is None else down
                if ticks_diff(ticks_ms(), down) >= PRESS_MS:
                    held = True
                    break
            else:
                down = None
            time.sleep_ms(10)
        for c in ((40, 40, 40), (0, 0, 0), (40, 40, 40)) if held else ():
            _led(c)
            time.sleep_ms(150)
        _led((0, 0, 0))
        return held
    except Exception:
        return False


# --- boot.py ----------------------------------------------------------------------------------
def boot(button=None):
    """Pick the slot and put it first on sys.path. Returns the state (None = legacy root install)."""
    global state
    st = load_state()
    if st is None:
        return None
    changed = False
    if button is None:
        button = _boot_window()
    if button:  # manual recovery: previous slot if there is one, never on trial, no automatic installs
        if st["prev"] and slot_manifest(st["prev"]) is not None:
            rollback(st, "recovery")
        else:
            st["event"] = {"kind": "recovery", "version": None}
        st["trials_left"] = None
        st["hold"] = True
        changed = True
    if st["prev"] is None and slot_manifest(st["active"]) is None:
        st["prev"] = _fallback(st)  # active slot broken, prev unknown: the other slot if it's complete
    prev_ok = st["prev"] is not None and slot_manifest(st["prev"]) is not None
    if prev_ok and (slot_manifest(st["active"]) is None
                    or (st["trials_left"] is not None and st["trials_left"] <= 0)):
        rollback(st)
        changed = True
    elif st["trials_left"] is not None and not prev_ok:
        st["trials_left"] = None  # nothing to roll back to: a trial can't end any other way
        changed = True
    if changed:
        write_state(st)
    d = slot_dir(st["active"])
    if d not in sys.path:
        sys.path.insert(0, d)
    state = st
    return st


# --- main.py ----------------------------------------------------------------------------------
def feed():
    """The app calls this every second. Once a watchdog exists it is fed for the rest of the boot."""
    global _settled
    if _wdt is not None:
        _wdt.feed()
    if not _settled and _t0 is not None and ticks_diff(ticks_ms(), _t0) >= EARLY_CRASH_MS:
        _settled = True


def disarm():
    """Stretch the watchdog to 24.8 days (it can't be stopped); feed() keeps feeding it."""
    global _wdt
    if _wdt is not None and machine is not None:
        _wdt = machine.WDT(timeout=WDT_OFF_MS)
        _wdt.feed()


def _crashes(n=None):
    """Boot-crash counter in RTC memory (survives machine.reset, not a power cut; no flash wear).
    Shares the RTC JSON with lumitron_coord's resume state."""
    if machine is None:
        return 0
    try:
        rtc = machine.RTC()
        raw = rtc.memory()
        d = json.loads(raw) if raw else {}
        if not isinstance(d, dict):
            d = {}
        if n is None:
            c = d.get("crash", 0)
            return c if isinstance(c, int) else 0
        d["crash"] = n
        rtc.memory(json.dumps(d).encode())
    except Exception:
        pass
    return 0


def healthy():
    """Called by the app once healthy on every boot: the crash-loop counter starts again."""
    global _settled
    _settled = True
    if _crashes():
        _crashes(0)


def commit():
    """Called by the app once healthy: end the trial. Returns True if it was on trial."""
    st = load_state()
    disarm()
    if st is None or st["trials_left"] is None:
        return False
    st["trials_left"] = None
    write_state(st)
    return True


def run():
    """Run the active slot's app. Returns only to drop to the REPL."""
    global _wdt, _t0, _settled
    st = state if state is not None else boot(False)
    entry = ENTRY
    if st is not None:
        m = slot_manifest(st["active"])
        if m is None or m.get("mpy") != MPY:
            p = _fallback(st)
            pm = slot_manifest(p) if p else None
            if pm is not None and pm.get("mpy") == MPY:
                print("[slotboot] slot %s needs mpy %r, this is %r: back to slot %s" % (
                    st["active"], m and m.get("mpy"), MPY, p))
                st["prev"] = p
                write_state(rollback(st, "abi"))
                if machine is not None:
                    machine.reset()
                return
            print("[slotboot] no slot matches this MicroPython (mpy %r): staying at the REPL" % MPY)
            _led((24, 0, 40))  # violet: ABI mismatch, app not running
            return
        entry = m.get("entry") or ENTRY
        if st["trials_left"] is not None:
            st["trials_left"] = max(0, st["trials_left"] - 1)
            write_state(st)
            if machine is not None:
                _wdt = machine.WDT(timeout=WDT_MS)
            print("[slotboot] slot %s on trial (%d boot(s) left after this)" % (st["active"], st["trials_left"]))
    t0 = _t0 = ticks_ms()
    _settled = False
    try:
        __import__(entry).main()
    except KeyboardInterrupt:
        disarm()
        print("[slotboot] interrupted: REPL")
        return
    except BaseException as e:  # noqa: B036 -- anything else restarts the board
        if hasattr(sys, "print_exception"):
            sys.print_exception(e)
        else:
            print("[slotboot] app crashed: %r" % (e,))
        early = not _settled and 0 <= ticks_diff(ticks_ms(), t0) < EARLY_CRASH_MS
        crashes = _crashes() + 1 if early else 0
        try:
            cur = load_state()
            can_roll = cur is not None and cur["prev"] is not None and slot_manifest(cur["prev"]) is not None
            if early and can_roll and cur["trials_left"] is None:
                cur["trials_left"] = PROBATION  # a committed slot crash-looping at boot: back on probation
                write_state(cur)
            elif early and not can_roll and crashes >= CRASH_LOOP:
                _crashes(0)
                disarm()
                _led((40, 0, 0))  # red, app not running: fix over USB
                print("[slotboot] %d boot crashes and nothing to roll back to: staying at the REPL" % crashes)
                return
        except Exception:
            pass
        _crashes(crashes)
        disarm()  # Ctrl-C in the delay below lands at the REPL: no 60 s watchdog may be left running there
        print("[slotboot] restarting in %d s (Ctrl-C for the REPL)" % (RESET_DELAY_MS // 1000))
        time.sleep_ms(RESET_DELAY_MS) if hasattr(time, "sleep_ms") else time.sleep(RESET_DELAY_MS / 1000)
        if machine is not None:
            machine.reset()
        return
    disarm()
