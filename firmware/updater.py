"""
updater.py -- The panel's OTA updater (protocol/OTA.md section 6). Lives inside the app slot, so a broken
updater rolls back with the release that shipped it; the frozen layer (slotboot.py) owns slot.json's
boot-time logic.

The coordinator owns one Updater:
  - run():        background task: trial health check + commit, the daily check in the 03:00-04:30 window,
                  plus one a day while the host reports away (unless a check already succeeded that day)
  - request(a):   the UDP/TCP `update` command: "check" / "install" (manual "Check now") / "dismiss" / "settings"
  - status():     the state reply's `update` object
Checks and installs run as coordinator *maintenance*: the scene fades out and is unloaded, the LEDs are blank,
the status LED shows `updating`, UDP control keeps answering (downloads yield to asyncio between chunks).

Desktop tests inject root / http / reset / settings / clock (tests/test_ota_sim.py).
"""

import gc
import json
import os
import random
import sys
import time

import lumitron_time
import slotboot
from lumitron_run import IS_MICROPYTHON, sleep_ms, ticks_diff, ticks_ms

try:
    import hashlib
    import binascii
except ImportError:  # pragma: no cover
    hashlib = binascii = None

DEFAULT_FEED = "https://tjedwards.github.io/lumitron"
CHANNELS = ("stable", "beta")
AUTO_MODES = ("auto", "notify", "off")
PRODUCT = "lumitron-panel"
SCHEMA = 1
CHUNK = 1024
MAX_FEED_BYTES = 16384
MAX_FILE_BYTES = 262144
MAX_FILES = 64
SPACE_MARGIN = 65536          # LittleFS copy-on-write metadata + the .tmp files
BLOCK = 4096
REASON_MAX = 60
UNHEALTHY_MS = 15 * 60000     # a trial that isn't healthy by then restarts to use up a boot
HTTP_TIMEOUT_S = 15
FILE_DEADLINE_MS = 120000     # one file (or the feed) must arrive within this
TRIALS = 3
HEALTH_UPTIME_MS = 60000
FIRST_CHECK_MS = 120000
WINDOW_START_MIN = 3 * 60     # fallback install window 03:00-05:00 local (when host away is absent/stale)
WINDOW_END_MIN = 5 * 60
CHECK_SPREAD_MIN = 90         # the daily check starts at a random minute in 03:00-04:30
AWAY_STALE_MS = 5 * 60000     # host away report expires after 5 min without a refresh
PATH_OK = "abcdefghijklmnopqrstuvwxyz0123456789_"
RESERVED = ("boot.py", "boot.mpy", "main.py", "main.mpy", "slotboot.py", "slotboot.mpy", "manifest.json",
            "slot.json", "ota_key.json", "device.json", "local_secrets.py", "local_secrets.mpy", "lumitron.json")
HEX = "0123456789abcdef"
EPOCH_OFFSET = 946684800 if time.gmtime(0)[0] == 2000 else 0  # report Unix seconds on a 2000-epoch port


class Fail(Exception):
    """An update step failed; the message is the short `reason` in the state reply."""


def version_key(v):
    """(X, Y, Z, beta) for 'X.Y.Z' or 'X.Y.Z-beta.N' (a release sorts after its betas); None if malformed."""
    if not isinstance(v, str) or len(v) > 24:
        return None
    beta = 10000
    if "-" in v:
        v, _, pre = v.partition("-")
        if not pre.startswith("beta."):
            return None
        beta = _num(pre[5:])
        if beta is None or beta == 0:
            return None
    parts = v.split(".")
    if len(parts) != 3:
        return None
    nums = [_num(p) for p in parts]
    if None in nums:
        return None
    return (nums[0], nums[1], nums[2], beta)


def _num(s):
    if not s or len(s) > 4 or not all(c in "0123456789" for c in s) or (len(s) > 1 and s[0] == "0"):
        return None
    return int(s)


def path_ok(p):
    if not isinstance(p, str) or p in RESERVED or "." not in p:
        return False
    name, _, ext = p.rpartition(".")
    return 0 < len(name) <= 40 and ext in ("mpy", "py", "json") and all(c in PATH_OK for c in name)


def files_base_ok(b):
    """Relative 'dir/dir/' path: segments of [a-z0-9._-], no '..', ends with '/' (or empty)."""
    if not isinstance(b, str) or len(b) > 80 or (b and not b.endswith("/")):
        return False
    for seg in b.split("/")[:-1]:
        if not seg or seg in (".", "..") or not all(c in PATH_OK or c in ".-" for c in seg):
            return False
    return True


def split_feed(raw):
    """(manifest bytes, signature bytes) of firmware.json (protocol/OTA.md section 4.2), or raise Fail."""
    raw = raw.rstrip(b"\r\n")
    if not raw.startswith(slotboot.FEED_PREFIX) or not raw.endswith(b'"}'):
        raise Fail("bad feed")
    i = raw.rfind(slotboot.FEED_MID)
    if i < 0:
        raise Fail("bad feed")
    sig_hex = raw[i + len(slotboot.FEED_MID):-2]
    if len(sig_hex) != 128 or not all(c in b"0123456789abcdef" for c in sig_hex):
        raise Fail("bad feed")
    try:
        sig = binascii.unhexlify(sig_hex)
    except Exception:
        raise Fail("bad feed")
    return raw[len(slotboot.FEED_PREFIX):i], sig


def check_manifest(m, channel):
    """Structure + this-panel checks after the signature verified. Raise Fail(reason)."""
    if not isinstance(m, dict) or m.get("schema") != SCHEMA or isinstance(m.get("schema"), bool):
        raise Fail("schema")
    if m.get("product") != PRODUCT:
        raise Fail("product")
    if version_key(m.get("version")) is None:
        raise Fail("bad version")
    if m.get("channel") != channel or channel not in CHANNELS:
        raise Fail("channel")
    files = m.get("files")
    if not isinstance(files, list) or not 0 < len(files) <= MAX_FILES:
        raise Fail("files")
    seen = set()
    for f in files:
        p = f.get("path") if isinstance(f, dict) else None
        if not path_ok(p) or p in seen:
            raise Fail("file path")
        seen.add(p)
        size = f.get("size")
        h = f.get("sha256")
        if not isinstance(size, int) or isinstance(size, bool) or not 0 <= size <= MAX_FILE_BYTES:
            raise Fail("file size")
        if not isinstance(h, str) or len(h) != 64 or not all(c in HEX for c in h):
            raise Fail("file hash")
    entry = m.get("entry")
    if not isinstance(entry, str) or (entry + ".mpy") not in seen and (entry + ".py") not in seen:
        raise Fail("entry")
    if not files_base_ok(m.get("files_base")):
        raise Fail("files_base")
    mb = m.get("min_boot")
    if not isinstance(mb, int) or isinstance(mb, bool) or mb > slotboot.BOOT_VERSION:
        raise Fail("boot layer too old")


def abi_ok(m, mpy=None, mp_version=None, mp_build=None):
    impl = sys.implementation
    mpy = getattr(impl, "_mpy", None) if mpy is None else mpy
    if mp_version is None:
        mp_version = ".".join(str(x) for x in impl.version[:3])
    if mp_build is None:
        mp_build = getattr(impl, "_build", None)
    mp = m.get("micropython") if isinstance(m.get("micropython"), dict) else {}
    return m.get("mpy") == mpy and mp.get("version") == mp_version and mp.get("build") == mp_build


def read_settings(dev):
    """OTA settings from device.json's sanitized dict (devices.load_device_json), with defaults."""
    dev = dev or {}
    channel = dev.get("channel", "stable")
    auto = dev.get("auto_update", "auto")
    feed = dev.get("feed_url", DEFAULT_FEED)
    dev_feed = dev.get("dev_feed") is True
    return {
        "channel": channel if channel in CHANNELS else "stable",
        "auto": auto if auto in AUTO_MODES else "auto",
        "feed": feed.rstrip("/") if isinstance(feed, str) else DEFAULT_FEED,
        "dev_feed": dev_feed,
    }


def _hex(h):
    return binascii.hexlify(h.digest()).decode()


def _deadline(t0, what):
    """A slow-drip server can't hold one request open for ever (each read has its own 15 s timeout)."""
    d = ticks_diff(ticks_ms(), t0)
    if d < 0 or d > FILE_DEADLINE_MS:
        raise Fail("timeout " + what)


class Updater:
    def __init__(self, coord, root=None, http=None, reset=None, settings=None, abi=None, clock=None):
        self.coord = coord
        self.root = root or slotboot.ROOT
        self._http = http
        self._reset = reset
        self._abi = abi or {}
        self._clock = clock              # () -> (local time tuple, unix s); tests
        if settings is None:
            import devices
            settings = read_settings(devices.load_device_json() if IS_MICROPYTHON else None)
        self.settings = settings
        self.state = "idle"
        self.reason = None
        self.available = None
        self.abi_blocked = None          # version that needs another MicroPython (LED `abi`)
        self.last_check = None
        self.progress = None
        self.busy = False
        self.t0 = ticks_ms()
        self._long_up = False            # uptime past 2^28 ms, latched (ticks_diff goes negative after ~6 days)
        self._wifi_seen = False
        self._healthy = False
        self._auto_day = None
        self._check_day = None           # day of the last successful feed check
        self._away_day = None            # day of the last away-triggered daily check (at most one a day)
        self._auto_min = WINDOW_START_MIN + random.getrandbits(8) % CHECK_SPREAD_MIN
        self._install_attempt = None     # (day, version) of last auto-install attempt (at most 1/version/day)
        self._usb_ok = False             # this manual install may run on the USB rail (the user is at the PC)
        self.key, self.key_name = self._load_key()
        st = self._slots()
        self.slot = st["active"] if st else None
        self.trial = bool(st and st["trials_left"] is not None)
        self._event = st["event"] if st else None   # cached: the status LED asks 4x a second
        self._hold = bool(st and st["hold"])
        m = self._with_root(slotboot.slot_manifest, self.slot) if self.slot else None
        self.version = m.get("version") if m and isinstance(m.get("version"), str) else "dev"
        self._disabled = self._why_disabled()
        if self._disabled:
            self.state = "disabled"
            self.reason = self._disabled

    # --- small helpers ----------------------------------------------------------------------
    def _slots(self):
        saved = slotboot.ROOT
        slotboot.ROOT = self.root
        try:
            return slotboot.load_state()
        finally:
            slotboot.ROOT = saved

    def _with_root(self, fn, *args):
        saved = slotboot.ROOT
        slotboot.ROOT = self.root
        try:
            return fn(*args)
        finally:
            slotboot.ROOT = saved

    def _load_key(self):
        try:
            with open(self.root + "ota_key.json") as f:
                k = json.load(f)
            key = binascii.unhexlify(k["ed25519"])
            if len(key) == 32:
                name = k.get("name")
                return key, name if isinstance(name, str) else "?"
        except Exception:
            pass
        return None, None

    def _why_disabled(self):
        if self.slot is None:
            return "no slot"
        if self.key is None:
            return "no key"
        feed = self.settings["feed"]
        if not (feed.startswith("https://") or (feed.startswith("http://") and self.settings["dev_feed"])):
            return "insecure feed"
        return None

    def _now(self):
        if self._clock:
            return self._clock()
        return lumitron_time.local_time(), int(time.time())

    def _uptime_ms(self):
        if not self._long_up:
            d = ticks_diff(ticks_ms(), self.t0)
            if 0 <= d < 1 << 28:
                return d
            self._long_up = True  # tick() looks every second, so this latches long before the wrap
        return 1 << 28

    def host_away(self):
        """True/False if the host reported away-ness within AWAY_STALE_MS, else None (stale/unknown)."""
        c = getattr(self.coord, "control", None)
        if c is None:
            return None
        away = getattr(c, "away", None)
        ts = getattr(c, "away_ms", None)
        if not isinstance(away, bool) or ts is None:
            return None
        age = ticks_diff(ticks_ms(), ts)
        if age < 0 or age > AWAY_STALE_MS:
            c.away_ms = None  # latch stale so ticks wraparound ~6 days later can't resurrect it
            return None
        return away

    def event(self):
        return self._event

    def led_states(self):
        """Extra status LED pulses (lumitron_led): rolled_back, abi."""
        s = []
        ev = self.event()
        if ev and ev.get("kind") == "rolled_back":
            s.append("rolled_back")
        if self.abi_blocked:
            s.append("abi")
        return s

    def status(self):
        return {
            "state": self.state,
            "available": self.available,
            "reason": self.reason,
            "last_check": self.last_check,
            "progress": self.progress,
            "auto": self.settings["auto"],
            "slot": self.slot,
            "trial": self.trial,
            "event": self._event,
            "hold": self._hold,
            "key": self.key_name,
        }

    # --- commands -----------------------------------------------------------------------------
    def request(self, action, req=None):
        if action == "settings":
            return self.set_settings(req or {})
        if action == "dismiss":
            st = self._slots()
            if st and st["event"] is not None:
                st["event"] = None
                self._with_root(slotboot.write_state, st)
            self._event = None
            if self.state == "failed":
                self.state, self.reason = "idle", None
            return self.status()
        if action not in ("check", "install"):
            raise ValueError("action must be check, install, dismiss or settings")
        if self._disabled:
            raise ValueError("updates disabled: " + self._disabled)
        if self.trial:
            raise ValueError("on trial")
        if self.busy:  # a resent request (same id) or a second click: report progress, start nothing
            return self.status()
        self._start(action, True, action == "install" and bool((req or {}).get("usb_ok")))
        return self.status()

    def set_settings(self, req):
        """`update` action "settings": auto_update and/or channel, saved in device.json (from the manager)."""
        new = {}
        if "auto" in req:
            if req["auto"] not in AUTO_MODES:
                raise ValueError("auto must be auto, notify or off")
            new["auto_update"] = req["auto"]
        if "channel" in req:
            if req["channel"] not in CHANNELS:
                raise ValueError("channel must be stable or beta")
            new["channel"] = req["channel"]
        if not new:
            raise ValueError("nothing to set (auto, channel)")
        if self.busy:
            raise ValueError("busy")
        path = self.root + "device.json"
        try:
            with open(path) as f:
                dev = json.load(f)
            if not isinstance(dev, dict):
                raise ValueError("device.json is not an object")
        except OSError:
            dev = {}
        dev.update(new)
        with open(path + ".tmp", "w") as f:
            f.write(json.dumps(dev))
        os.rename(path + ".tmp", path)
        if "auto_update" in new:
            self.settings["auto"] = new["auto_update"]
        if "channel" in new and new["channel"] != self.settings["channel"]:
            self.settings["channel"] = new["channel"]
            self.available = None
            self.abi_blocked = None
            if self.state in ("available", "failed"):
                self.state, self.reason = "idle", None
        return self.status()

    def _start(self, action, manual, usb_ok=False):
        self.busy = True
        self.state, self.reason = "checking", None
        self._usb_ok = bool(manual and usb_ok)

        async def job():
            try:
                await self.check_and_install(action == "install", manual)
            finally:
                self.busy = False
                self._usb_ok = False
        try:
            self.coord.request_maintenance(job)
        except Exception:
            self.busy = False
            self._usb_ok = False
            self.state = "idle"
            raise

    # --- background ---------------------------------------------------------------------------
    async def run(self):
        while True:
            await sleep_ms(1000 if (self.trial or not self._healthy) else 15000)
            try:
                self.tick()
            except Exception as e:
                print("[ota] tick error: %r" % (e,))
                if self.trial and self._uptime_ms() >= UNHEALTHY_MS:  # a broken tick() can't commit: use up a boot
                    self._do_reset()

    def _wifi_up(self):
        net = getattr(self.coord, "net", None)
        return net is not None and net.is_connected()

    def _wifi_wanted(self):
        import lumitron_net
        return bool(lumitron_net.WIFI_SSID) and self.coord.config.get("wifi", True)

    def _app_health(self):
        """None if the app itself runs (ends the frozen layer's crash-loop count), else what is missing."""
        c = self.coord
        if c.scene_seq <= 0 or self._uptime_ms() < HEALTH_UPTIME_MS:
            return "starting"
        if c.scene_error is not None or getattr(c, "_idle", False):
            return "scene error"
        return None

    def _health(self):
        """None if healthy enough to commit a trial, else what is missing (protocol/OTA.md section 5.4)."""
        why = self._app_health()
        if why:
            return why
        if self._wifi_wanted() and not self._wifi_seen:
            return "no wifi"
        try:
            import ota_ed25519  # noqa: F401 -- the next update needs it: prove it loads before committing
        except Exception:
            return "verifier broken"
        if self.key is None or self.version == "dev":
            return "no key or manifest"
        return None

    def tick(self):
        up = self._uptime_ms()
        away = self.host_away()  # expire stale away_ms every tick so ticks_ms() wraparound can't resurrect it
        if self._wifi_up():
            self._wifi_seen = True
        if not self._healthy and self._app_health() is None:
            self._healthy = True
            self._with_root(slotboot.healthy)
            diag = getattr(self.coord, "diag", None)
            if diag is not None:
                diag.crash_cleared()
        if self.trial:
            why = self._health()
            if why is None:
                self._with_root(slotboot.commit)
                self.trial = False
                print("[ota] %s committed on slot %s" % (self.version, self.slot))
            elif up >= UNHEALTHY_MS:
                print("[ota] trial still unhealthy after 15 min (%s): restarting to use up a boot" % why)
                self._do_reset()
            return
        if self._disabled or self.busy or up < FIRST_CHECK_MS or self.settings["auto"] == "off":
            return
        if not lumitron_time.time_valid():
            return
        lt, _ = self._now()
        day = lt[7] + lt[0] * 400
        minute = lt[3] * 60 + lt[4]
        if day != self._auto_day and self._auto_min <= minute < WINDOW_END_MIN - 15:
            self._auto_day = day
            st = self._slots()
            install = self.settings["auto"] == "auto" and not (st and st["hold"])
            print("[ota] daily check (%s)" % ("install" if install else "check only"))
            self._start("install" if install else "check", False)
            return
        if (self.settings["auto"] == "auto" and not self._hold
                and self.state == "available" and self.available is not None
                and self._install_attempt != (day, self.available)
                and away is True):
            self.coord.power.poll()
            if self.coord.power.rail == "main":
                st = self._slots()
                if st and st["hold"]:
                    self._hold = True
                elif st and self.available in st["bad"]:
                    self.reason = "bad version"
                    self._install_attempt = (day, self.available)
                else:
                    self._install_attempt = (day, self.available)
                    print("[ota] away on main power: installing %s" % self.available)
                    self._start("install", False)
                    return
        if away is True and day != self._away_day and day != self._check_day and self._wifi_up():
            # The PC (and so this panel) is often off at night: also run the daily check while the user is
            # away, once a day unless a check already succeeded today. Check only (a stale `available` gets
            # refreshed, so a hotfix for a bad or held version is still found); with auto, the away install
            # above picks a new version up on the next tick. Separate from the night window's _auto_day so a
            # failure in one never uses up the other.
            self._away_day = day
            print("[ota] daily check (away)")
            self._start("check", False)

    # --- check + install -----------------------------------------------------------------------
    async def check_and_install(self, install, manual):
        try:
            raw, m = await self.check()
            if install and manual:
                self._clear_hold()
            if m is None or not install:
                return
            why = self.gates(manual)
            if why:
                self.reason = why
                return
            if m["version"] in self._slots()["bad"] and not manual:
                self.reason = "bad version"
                return
            if not manual:
                lt, _ = self._now()
                self._install_attempt = (lt[7] + lt[0] * 400, m["version"])
            await self.install(raw, m, manual)
        except Fail as e:
            self.state, self.reason = "failed", str(e)[:REASON_MAX]
            print("[ota] failed: %s" % e)
        except Exception as e:
            self.state, self.reason = "failed", ("error: %r" % (e,))[:REASON_MAX]
            print("[ota] error: %r" % (e,))
        finally:
            self.progress = None
            gc.collect()

    def _clear_hold(self):
        st = self._slots()
        if st and st["hold"]:
            st["hold"] = False
            self._with_root(slotboot.write_state, st)
        self._hold = False

    async def check(self):
        """Fetch + verify the feed. Returns (raw, manifest) of a newer installable version, else (None, None)."""
        self.state, self.reason = "checking", None
        if not self._wifi_up():
            raise Fail("no wifi")
        gc.collect()
        url = "%s/%s/firmware.json" % (self.settings["feed"], self.settings["channel"])
        raw = await self._get(url, MAX_FEED_BYTES)
        body, sig = split_feed(raw)
        gc.collect()
        import ota_ed25519
        ok = await ota_ed25519.verify_async(self.key, body, sig, lambda: sleep_ms(0))
        gc.collect()
        if not ok:
            raise Fail("bad signature")
        try:
            m = json.loads(body)
        except Exception:
            raise Fail("bad manifest")
        check_manifest(m, self.settings["channel"])
        if self._clock or lumitron_time.time_valid():  # no year-2000 timestamps before NTP
            lt, unix = self._now()
            self.last_check = unix + EPOCH_OFFSET
            self._check_day = lt[7] + lt[0] * 400  # any good check today (manual too) stands in for the away one
        v = m["version"]
        mine = version_key(self.version)
        if mine is not None and version_key(v) <= mine:
            self.state, self.available, self.abi_blocked = "idle", None, None
            return None, None
        if not abi_ok(m, **self._abi):
            self.abi_blocked = v
            self.available = None
            raise Fail("abi")
        self.abi_blocked = None
        if self._same_files(m):
            # a release that changed only the PC app: installing it would flip slots and restart for nothing.
            # Take its version tag instead, so the panel reports the latest release rather than an older one
            self.state, self.available = "idle", None
            self._adopt(raw, v)
            return None, None
        self.available = v
        self.state = "available"
        print("[ota] %s available (running %s)" % (v, self.version))
        return raw, m

    def _adopt(self, raw, v):
        """Same-files release `v`: write its verified signed manifest over the active slot's (written to a
        temp file, then renamed), so the panel runs and reports `v`. Only the version tag changes: no download,
        slot flip or restart. Skipped on the USB rail like any flash write (the next check retries)."""
        p = self.coord.power
        p.poll()
        if p.rail != "main" and not self._usb_ok:
            print("[ota] %s has the same files as %s: version kept (USB power)" % (v, self.version))
            return
        st = self._slots()
        if not st:
            return
        d = self.root + "slot_" + st["active"]
        try:
            tmp = d + "/manifest.json.tmp"
            with open(tmp, "wb") as fo:
                fo.write(raw)
            os.rename(tmp, d + "/manifest.json")
        except Exception as e:  # the old tag stays: still runs, the next check retries
            print("[ota] could not take version %s: %r" % (v, e))
            return
        print("[ota] %s has the same files as %s: now %s (nothing to install)" % (v, self.version, v))
        self.version = v

    def _same_files(self, m):
        """True if every file of manifest `m` (path, size, sha256) and its entry match the active slot's."""
        st = self._slots()
        if not st:
            return False
        cur = self._with_root(slotboot.slot_manifest, st["active"])
        if not isinstance(cur, dict) or cur.get("entry") != m["entry"] or not isinstance(cur.get("files"), list):
            return False
        have = set()
        for f in cur["files"]:
            if not isinstance(f, dict):
                return False
            have.add((f.get("path"), f.get("size"), f.get("sha256")))
        return have == set((f["path"], f["size"], f["sha256"]) for f in m["files"])

    def gates(self, manual):
        """Reason an install can't start now, or None."""
        if not lumitron_time.time_valid():
            return "no time"
        self.coord.power.poll()  # the check took seconds: the PC may have gone to sleep meanwhile
        if self.coord.power.rail != "main" and not (manual and self._usb_ok):
            return "rail usb"
        if not manual:
            away = self.host_away()
            if away is True:
                return None
            if away is False:
                return "user present"
            lt, _ = self._now()
            minute = lt[3] * 60 + lt[4]
            if not WINDOW_START_MIN <= minute < WINDOW_END_MIN:
                return "outside window"
        return None

    def _free_bytes(self):
        try:
            s = os.statvfs(self.root)
            return s[0] * s[4]
        except Exception:
            return None

    async def install(self, raw, m, manual=False):
        st = self._slots()
        target = "b" if st["active"] == "a" else "a"
        d = self.root + "slot_" + target
        files = m["files"]
        need = sum(-(-f["size"] // BLOCK) * BLOCK for f in files) + -(-len(raw) // BLOCK) * BLOCK + SPACE_MARGIN
        self.state = "downloading"
        self._rail_ok()
        self._wipe(d)
        free = self._free_bytes()
        if free is not None and free < need:
            raise Fail("no space")
        cur = self._with_root(slotboot.slot_manifest, st["active"]) or {}
        have = {}
        for f in cur.get("files", ()):
            if isinstance(f, dict):
                have[f.get("path")] = (f.get("sha256"), f.get("size"))
        base = "%s/%s/%s" % (self.settings["feed"], self.settings["channel"], m["files_base"])
        try:
            for i, f in enumerate(files):
                self.progress = [i, len(files)]
                self._rail_ok()
                p = f["path"]
                dst = d + "/" + p
                if have.get(p) == (f["sha256"], f["size"]):
                    await self._copy(self.root + "slot_" + st["active"] + "/" + p, dst, f)
                else:
                    await self._download(base + p, dst, f)
            self.progress = [len(files), len(files)]
            self._rail_ok()
            self.state = "installing"
            tmp = d + "/manifest.json.tmp"
            with open(tmp, "wb") as fo:
                fo.write(raw)
            os.rename(tmp, d + "/manifest.json")
        except BaseException:
            if self.coord.power.rail == "main" or self._usb_ok:  # no flash writes on USB standby power; the next install wipes
                self._wipe(d)
            raise
        st = self._slots()
        st["prev"], st["active"] = st["active"], target
        st["trials_left"] = TRIALS
        st["event"] = None
        st["hold"] = False
        if manual and m["version"] in st["bad"]:
            st["bad"].remove(m["version"])
        self._with_root(slotboot.write_state, st)
        print("[ota] installed %s into slot %s: restarting" % (m["version"], target))
        await sleep_ms(200)
        self._do_reset()

    def _rail_ok(self):
        """The PC can go to sleep mid-download: stop writing flash on the USB rail (unless the user asked for a
        manual install on USB power: `usb_ok`, OTA.md section 6.2)."""
        p = self.coord.power
        p.poll()
        if p.rail != "main" and not self._usb_ok:
            raise Fail("rail usb")

    def _do_reset(self):
        if self._reset:
            self._reset()
            return
        diag = getattr(self.coord, "diag", None)
        if diag is not None:
            diag.mark_restart("update")  # the next boot reports why it restarted
        import machine
        machine.reset()

    def _wipe(self, d):
        try:
            names = os.listdir(d)
        except OSError:
            os.mkdir(d)
            return
        if "manifest.json" in names:  # first: the slot stops being complete before anything else goes
            os.remove(d + "/manifest.json")
        for n in names:
            if n != "manifest.json":
                os.remove(d + "/" + n)

    async def _copy(self, src, dst, f):
        h = hashlib.sha256()
        n = 0
        buf = bytearray(CHUNK)
        with open(src, "rb") as fi:
            with open(dst, "wb") as fo:
                while True:
                    k = fi.readinto(buf)
                    if not k:
                        break
                    n += k
                    if n > f["size"]:
                        break
                    mv = memoryview(buf)[:k]
                    fo.write(mv)
                    h.update(mv)
                    await sleep_ms(0)
        if n != f["size"] or _hex(h) != f["sha256"]:
            raise Fail("copy mismatch " + f["path"])

    async def _download(self, url, dst, f):
        gc.collect()
        stream, close = self._open(url)
        h = hashlib.sha256()
        n = 0
        buf = bytearray(CHUNK)
        t0 = ticks_ms()
        try:
            with open(dst, "wb") as fo:
                while True:
                    k = stream.readinto(buf)
                    if not k:
                        break
                    _deadline(t0, f["path"])
                    n += k
                    if n > f["size"]:
                        raise Fail("too long " + f["path"])
                    mv = memoryview(buf)[:k]
                    fo.write(mv)
                    h.update(mv)
                    await sleep_ms(0)
        finally:
            close()
        if n != f["size"]:
            raise Fail("short read " + f["path"])
        if _hex(h) != f["sha256"]:
            raise Fail("hash " + f["path"])

    async def _get(self, url, cap):
        stream, close = self._open(url)
        out = bytearray()
        buf = bytearray(CHUNK)
        t0 = ticks_ms()
        try:
            while True:
                k = stream.readinto(buf)
                if not k:
                    break
                _deadline(t0, "feed")
                out.extend(memoryview(buf)[:k])
                if len(out) > cap:
                    raise Fail("feed too big")
                await sleep_ms(0)
        finally:
            close()
        return bytes(out)

    def _open(self, url):
        """(stream with readinto, close function). Raises Fail on an HTTP error."""
        if self._http is not None:
            return self._http(url)
        if IS_MICROPYTHON:
            import requests
            try:
                r = requests.get(url, headers={"Accept-Encoding": "identity"}, timeout=HTTP_TIMEOUT_S)
            except Exception as e:
                raise Fail("net: %s" % (e,))
            if r.status_code != 200:
                r.close()
                raise Fail("http %d" % r.status_code)
            return r.raw, r.close
        import urllib.request
        try:
            resp = urllib.request.urlopen(url, timeout=HTTP_TIMEOUT_S)
        except Exception as e:
            raise Fail("net: %s" % (e,))
        return resp, resp.close
