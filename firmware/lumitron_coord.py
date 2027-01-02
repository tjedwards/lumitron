"""
lumitron_coord.py -- The demo coordinator: plays one selected scene forever, with fades and leases.

  mpremote run coord_main.py          (or copy coord_main.py to the board as main.py)
  python3 coord_main.py               (desktop simulator)

What it does:
  - One NeoPixel, one Output stage, one Power budget shared by every scene.
  - WiFi + NTP at boot (cyan scan beam), then a background task keeps WiFi up and
    resyncs NTP (lumitron_net).
  - Single selection from lumitron.json (`selection.scene`, else first valid entry
    of a legacy `playlist`, else `scenes.DEFAULT_SCENE` = "forest"; falls back once to
    legacy `buddy_config.json` if `lumitron.json` is missing). Plays forever with
    no automatic scene progression. Each scene's `run(ctx)` runs as an asyncio task;
    switches fade the output level in/out (folded into the LUT, so fades cost nothing),
    cancel the task (its `finally:` still runs) and unload the scene's modules.
  - Overlays (ov_clock) persist across scenes; a scene can hide some (HIDE_OVERLAYS).
  - PC control (lumitron_control): play (selection or lease with for_s), release (end play
    lease), replace-mode dim (manual or lease), overlay (with optional lease), events,
    reload, led, TCP config push / check_config / scenes.
  - Master dim precedence: PC dim lease > PC manual dim > base config dim (default 1.0).
  - Overlay leases (PC `overlay` with for_s) sit on top of the config: when one expires
    the overlay goes back to what the config says (removed if it has none).
  - Power: every scene runs on both rails; the ACL in lumitron_out dims frames to fit the
    active rail budget (main +5V or USB via PC sleep/shutdown event or rail sense pin).
  - Crash containment: a scene that fails to import or raises is logged and skipped for
    SKIP_FAILED_S. If nothing is playable the panel idles dark. A config that fails to
    apply falls back to the defaults (never a boot loop).
  - Status light (lumitron_led): the board's own RGB LED shows boot / WiFi / PC contact /
    USB rail / time / scene-failure states; the PC can override it (`led` command).
  - Memory safety valve: if the GC heap or the executable (viper) heap runs low after a
    scene, the reset count goes into RTC memory and the board soft-resets (QSTRs and
    native code are never freed).

lumitron.json (all keys optional):
  {
    "selection": {"scene": "forest"},
    "fade_ms": 800,
    "wifi": true,
    "control": true,
    "low_heap_kb": 600,
    "dim": 1.0,
    "overlays": {"clock": {"layout": "stack", "anchor": "tr"}},
    "status_led_level": 1.0
  }
  Legacy keys (`playlist`, `shuffle`, `schedule`, `brightness_curve`, `usb_scene`,
  `dim_cap`, dict `dim`) are accepted and ignored (logged once) during transition.

Desktop environment:
  LUMITRON_COORD_S=N     stop the coordinator after N seconds
  LUMITRON_CONFIG=path   config file to use (default lumitron.json)
"""

import gc
import json
import os
import sys

import lumitron_diag
import lumitron_led
import lumitron_mdns
import lumitron_net
import lumitron_run
import lumitron_time
import devices
import scenes
from lumitron_net import Net
from lumitron_out import Output
from lumitron_power import Power
from lumitron_run import IS_MICROPYTHON, Ctx, asyncio, frame_hash, sleep_ms, ticks_add, ticks_diff, ticks_ms, wait_event

if IS_MICROPYTHON:
    import machine

CONFIG_FILE = "lumitron.json"
LEGACY_CONFIG_FILE = "buddy_config.json"
SKIP_FAILED_S = 600          # a failing scene is skipped this long before retrying
TICK_MS = 20                 # coordinator control loop period (fades, timing)
LOW_EXEC_KB = 16             # soft-reset when the executable (viper code) heap's largest block drops below this
PC_LINK_MS = 20000           # status LED shows "pc" while a PC request came this recently (the PC daemon polls every 5 s)
LEGACY_KEYS = ("playlist", "shuffle", "schedule", "brightness_curve", "usb_scene", "dim_cap")
DEFAULT_BRIGHTNESS_STANDARD = 1.0  # 100 % of each scene's tuned max_brightness (reproduces pre-Phase-3 look)
DEFAULT_BRIGHTNESS_HDR = 1.0
DEFAULT_PREVIEW_S = 30.0
DEFAULTS = {
    "selection": None,       # None -> legacy playlist first valid entry, else scenes.DEFAULT_SCENE
    "brightness": {"standard": DEFAULT_BRIGHTNESS_STANDARD, "hdr": DEFAULT_BRIGHTNESS_HDR},
    "scenes": {},            # per-scene overrides: {<name>: {"brightness": 0..1|null, "hdr": 0..1|null,
                             #   "clock": {...clock options}|null}}; brightness/hdr are relative to
                             #   the global ones (effective = scene x global, null = 1.0, see
                             #   _scene_brightness); a scene's clock options replace the global
                             #   ones (show/hide stays global, see _clock_options)
    "orientation": {"invert_x": False, "invert_y": False, "landscape": False},
    "fade_ms": 800,
    "wifi": True,
    "control": True,
    "low_heap_kb": 600,
    "dim": 1.0,
    "overlays": {},          # e.g. {"clock": {"layout": "stack", "anchor": "tr"}} (see ov_clock.py)
    "status_led": {"level": lumitron_led.DEFAULT_LEVEL, "states": {}},
    "status_led_level": None,  # legacy alias for status_led.level (0..1)
}

# Shared runtime / stdlib modules a scene may import first: never unloaded with the scene.
KEEP_MODULES = (
    "devices", "scenes", "local_secrets", "lumitron_coord", "lumitron_run", "lumitron_out",
    "lumitron_power", "lumitron_net", "lumitron_time", "lumitron_font", "lumitron_mock",
    "lumitron_control", "lumitron_http", "lumitron_mdns", "lumitron_picture", "lumitron_led",
    "lumitron_diag", "ov_clock", "ov_marquee", "ov_orient", "ov_pin", "lumitron_glyphs",
    "lumitron_marquee_link", "json", "math", "random", "array", "socket",
    "struct", "select", "errno", "updater", "slotboot", "ota_ed25519",
)
# Scene modules with viper / native functions: kept after their first import. MicroPython on the ESP32 puts native
# code in the executable heap and never gives it back when a module is unloaded, so re-importing these on every
# play used that heap up within an hour or two of "random" and forced a reset (LOW_EXEC_KB). Kept, their code is
# compiled once; their module-level data is fixed tables, and each run() builds its own state.
# tools/check_runtime.py checks every bundled module with such functions is here or in KEEP_MODULES.
KEEP_NATIVE = (
    "lumitron_parallax", "demo_fire", "demo_matrix", "demo_mouse", "demo_marquee",
    "demo_skycolor", "demo_spin", "demo_aquarium",
)
WDT_FEED_MS = 1000           # feed the frozen layer's trial watchdog (slotboot, 60 s timeout) this often
BUTTON_PIN = 0               # BOOT button (GPIO0, active low): a short press skips to the next "random" pick
BUTTON_DEBOUNCE_MS = 30      # a level must hold this long to count
BUTTON_LONG_MS = 1500        # held longer: not a press (slotboot's boot window uses a hold)
BUTTON_GAP_MS = 600          # at most one skip this often


class Button:
    """Debounced BOOT button, polled: poll(now) is True once per short press, on release. Starts as if held,
    so it arms only once seen released (BOOT still held from slotboot's window never skips)."""

    def __init__(self, pin=None):
        self.pin = pin
        if pin is None and IS_MICROPYTHON:
            try:
                self.pin = machine.Pin(BUTTON_PIN, machine.Pin.IN, machine.Pin.PULL_UP)
            except Exception:
                self.pin = None
        self._raw = True       # last raw level (True = pressed)
        self._raw_t = 0        # when it last changed
        self._down = True      # debounced level
        self._down_t = None    # debounced press start, None until armed

    def poll(self, now):
        if self.pin is None:
            return False
        raw = self.pin.value() == 0
        if raw != self._raw:
            self._raw = raw
            self._raw_t = now
            return False
        if raw == self._down or ticks_diff(now, self._raw_t) < BUTTON_DEBOUNCE_MS:
            return False
        self._down = raw
        if raw:
            self._down_t = now
            return False
        t, self._down_t = self._down_t, None
        return t is not None and ticks_diff(now, t) < BUTTON_LONG_MS


def _env(name, default=None):
    if IS_MICROPYTHON or not hasattr(os, "environ"):
        return default
    return os.environ.get(name, default)


def config_path():
    return _env("LUMITRON_CONFIG", CONFIG_FILE)


def _legacy_config_path(path):
    """Sibling legacy buddy_config.json path when `path` targets lumitron.json, else None."""
    if path == CONFIG_FILE:
        return LEGACY_CONFIG_FILE
    if path.endswith("/" + CONFIG_FILE) or path.endswith("\\" + CONFIG_FILE):  # backslash: desktop sim on Windows
        return path[:-len(CONFIG_FILE)] + LEGACY_CONFIG_FILE
    return None


def file_hash(path):
    try:
        with open(path, "rb") as f:
            return "%08x" % frame_hash(f.read())
    except OSError:
        return None


def load_config_with_path(path=None):
    """Load config JSON, returning (cfg_dict, loaded_path_or_None)."""
    cfg = dict(DEFAULTS)
    path = path or config_path()
    try:
        f = open(path)
        src = path
    except OSError:
        legacy = _legacy_config_path(path)
        if not legacy:
            return cfg, None
        try:
            f = open(legacy)
            src = legacy
        except OSError:
            return cfg, None
    try:
        try:
            user = json.load(f)
        finally:
            f.close()
        if isinstance(user, dict):
            for k in user:
                cfg[k] = user[k]
            if src != path:
                print("[coord] config: %s (legacy fallback; next save writes %s)" % (src, path))
            else:
                print("[coord] config: %s" % src)
        else:
            print("[coord] %s is not a JSON object; using defaults" % src)
    except ValueError as e:
        print("[coord] bad %s (%s); using defaults" % (src, e))
    return cfg, src


def load_config(path=None):
    return load_config_with_path(path)[0]


def make_entry(name, for_s=None, params=None):
    """Scene entry for a registered scene, or None. for_s=None means play forever."""
    reg = scenes.SCENES.get(name)
    if reg is None:
        return None
    p = dict(reg.get("params") or {})
    if params:
        p.update(params)
    dur = float(for_s) if for_s is not None else None
    return {"scene": name, "module": reg["module"], "params": p,
            "for_s": dur, "leased": dur is not None}


def resolve_selection(config):
    """Scene to play: selection.scene if valid; else first valid legacy playlist entry; else default."""
    sel = config.get("selection")
    if isinstance(sel, dict):
        name = sel.get("scene")
        if _selectable(name):
            return name
    pl = config.get("playlist")
    if isinstance(pl, list):
        for item in pl:
            if isinstance(item, str):
                name = item
            elif isinstance(item, dict):
                name = item.get("scene")
            else:
                name = None
            if _selectable(name):
                return name
    return scenes.DEFAULT_SCENE


def _selectable(name):
    """A scene the selection may name: registered and not a hidden notify scene (picture)."""
    reg = scenes.SCENES.get(name) if isinstance(name, str) else None
    return reg is not None and reg.get("kind") != "notify"


# --- Resume state in RTC memory (survives reset, no flash wear; shares RTC JSON with slotboot) ---
_RTC_CACHE = None


def load_resume():
    global _RTC_CACHE
    if not IS_MICROPYTHON:
        return {}
    if _RTC_CACHE is None:
        _RTC_CACHE = {}
        try:
            raw = machine.RTC().memory()
            obj = json.loads(raw) if raw else None
            if isinstance(obj, dict):
                _RTC_CACHE = obj
        except Exception:
            pass
    return dict(_RTC_CACHE)


def save_resume(state):
    if not IS_MICROPYTHON:
        return
    try:
        if _RTC_CACHE is None:
            load_resume()
        _RTC_CACHE.update(state)
        machine.RTC().memory(json.dumps(_RTC_CACHE).encode())
    except Exception as e:
        print("[coord] RTC memory write failed: %s" % e)


def _feed_wdt():
    """Feed the frozen layer's trial watchdog (no-op when not on trial, or off the board)."""
    sb = sys.modules.get("slotboot")
    if sb is not None:
        sb.feed()


def print_exc(e):
    if hasattr(sys, "print_exception"):
        sys.print_exception(e)
    else:
        import traceback
        traceback.print_exception(type(e), e, e.__traceback__)


def exec_heap_largest():
    """Largest free block (bytes) of the executable heap that viper code goes into, or None."""
    if not IS_MICROPYTHON:
        return None
    try:
        import esp32
        regions = esp32.idf_heap_info(esp32.HEAP_EXEC)
        return max(r[2] for r in regions) if regions else None
    except Exception:
        return None


class Coordinator:
    def __init__(self, config=None):
        lumitron_run.set_cpu_freq()
        self.config_path = config_path()
        self.cfg = devices.get_device_config()
        self.idx_flat = devices.build_index_table(self.cfg)
        self.np = lumitron_run.get_np(self.cfg, "COORDINATOR")
        self.power = Power(self.cfg)
        self.out = Output(self.cfg, self.idx_flat, self.np, self.power)
        self.net = Net(hostname=lumitron_mdns.hostname_for(self.cfg))
        self.led = lumitron_led.StatusLed(self.cfg)
        self._booted = False
        self._idle = False         # nothing playable: run() idles dark
        self._pc_expired = None    # last_pc_ms value already seen as stale (ticks wrap guard)
        self._warned_legacy = set()
        self.control = None
        self.http = None
        self.mdns = None
        self.phone_override = False
        self._override_presence = None
        self._pin_ov = None        # active 4-digit pairing PIN overlay (ov_pin.PinOverlay)
        self._marquee_link = None  # coordinator-owned UDP 5011 receiver while marquee overlay is on
        self.http_image = None     # (bytes sRGB top-row-first, seq) pushed via HTTP POST /api/image
        self._http_img_seq = 0
        self._tasks = []
        self.failed_until = {}     # scene name -> ticks_ms when it may run again
        self.switch_to = None      # set by commands: fade out the current scene now
        self.pending = None        # leased (or parameterized) entry to play next
        self.selection = scenes.DEFAULT_SCENE
        self.random_round = False  # the scene playing (or about to) was picked by the "random" selection
        self._random_last = None   # its last pick: the next round picks another
        self.current = None
        self.current_entry = None
        self.current_ctx = None
        self.scene_seq = 0         # incremented when a newly switched-to scene presents its first frame
        self.scene_error = None    # {"scene", "error"} for last failed switch/crash, else None
        self._starting = None      # scene name loading / awaiting first frame
        self._fade_target = None   # target scene while fading out the current one
        self._recovering_error = False
        self.plays = 0
        self.stop_at = None
        self.resets = 0
        self._t0 = 0               # current scene start (ticks)
        self._dur = None           # current lease duration (ms), or None for forever
        self._fading_out = False
        self._reload = False
        # master dim: ramps from _dim_from to _dim_to over _dim_ms starting at _dim_t0
        self._dim_from = self._dim_to = 1.0
        self._dim_t0 = 0
        self._dim_ms = 0
        self._base_dim = 1.0
        self.manual_dim = None     # PC dim without a lease (until cleared with level null)
        self._dim_lease = None     # replace lease: (level, expiry ticks)
        self._ov_leases = {}       # overlay name -> (leased visibility, expiry ticks)
        self.brightness_standard = DEFAULT_BRIGHTNESS_STANDARD
        self.brightness_hdr = DEFAULT_BRIGHTNESS_HDR
        self.scene_brightness = {}
        self.scene_params = {}
        self._cfg_orient = (False, False, False)
        self._orient = (False, False, False)
        self._orient_preview = None  # (inv_x, inv_y, landscape, until_ticks) while preview lease active
        self.config_hash = None
        self.maintenance = None    # async job (OTA check/install) to run between scenes, LEDs blank
        self._wdt_t = 0
        self.button = Button()
        self._skip_t = None        # last button skip (ticks)
        self._wake = asyncio.Event()
        self._hk_wake = asyncio.Event()
        self.ota = None
        if config is not None:
            self._apply_config(config)
        else:
            loaded, loaded_path = load_config_with_path(self.config_path)
            self._apply_config(loaded, loaded_path)
        resume = load_resume()
        self.resets = int(resume.get("resets", 0))
        # Why this boot happened (before slotboot.healthy() clears its crash counter), chip temperature
        self.diag = lumitron_diag.Diag(load_resume, save_resume, ticks_ms())
        stop_s = _env("LUMITRON_COORD_S")
        if stop_s:
            self.stop_at = ticks_add(ticks_ms(), int(float(stop_s) * 1000))
        self.led.set_states(("ok", "boot"), ticks_ms())  # last: status_led is applied by now
        self.led.show()
        try:
            import updater  # in the slot: protocol/OTA.md section 6
            self.ota = updater.Updater(self)
        except Exception as e:
            print("[coord] OTA updater unavailable:")
            print_exc(e)

    # --- configuration ------------------------------------------------------------------
    def _warn_legacy(self, obj):
        if not isinstance(obj, dict):
            return
        for k in LEGACY_KEYS:
            if k in obj and k not in self._warned_legacy:
                self._warned_legacy.add(k)
                print("[coord] ignoring legacy config key '%s'" % k)
        if isinstance(obj.get("dim"), dict) and "dim" not in self._warned_legacy:
            self._warned_legacy.add("dim")
            print("[coord] ignoring legacy config key 'dim' (cap fields)")

    def _validate_overlays(self, ov):
        if ov is None:
            return None
        if not isinstance(ov, dict):
            return "overlays must be an object"
        clock = ov.get("clock")
        if clock is not None and not isinstance(clock, bool):
            if not isinstance(clock, dict):
                return "overlays.clock must be an object, boolean, or null"
            import ov_clock
            err = ov_clock.validate_settings(clock)
            if err:
                return err
            ov_clock.ClockOverlay(self.cfg, clock)
        mq = ov.get("marquee")
        if mq is not None and not isinstance(mq, bool):
            if not isinstance(mq, dict):
                return "overlays.marquee must be an object, boolean, or null"
            import ov_marquee
            err = ov_marquee.validate_settings(mq)
            if err:
                return err
        return None

    def validate_config(self, obj):
        """Dry-run a config (from a PC push). Returns an error string, or None if it is OK."""
        try:
            if not isinstance(obj, dict):
                return "not a JSON object"
            self._warn_legacy(obj)
            c = dict(DEFAULTS)
            c.update(obj)
            sel = obj.get("selection")
            if sel is not None:
                if not isinstance(sel, dict):
                    return "selection must be an object"
                sc = sel.get("scene")
                if sc is not None:
                    if not isinstance(sc, str):
                        return "selection.scene must be a string"
                    if sc not in scenes.SCENES or scenes.SCENES[sc].get("kind") == "notify":
                        return "unknown scene in selection"
                err = self._validate_overlays(sel.get("overlays"))
                if err:
                    return err
            for k in ("fade_ms", "low_heap_kb"):
                float(c[k])
            if not isinstance(obj.get("dim"), dict):
                if not _unit(c["dim"]):
                    return "dim must be 0..1"
            if obj.get("status_led_level") is not None and not _unit(obj["status_led_level"]):
                return "status_led_level must be 0..1"
            sled = obj.get("status_led")
            if sled is not None:
                if not isinstance(sled, dict):
                    return "status_led must be an object"
                if "level" in sled and sled["level"] is not None and not _unit(sled["level"]):
                    return "status_led.level must be 0..1"
                sts = sled.get("states")
                if sts is not None:
                    if not isinstance(sts, dict):
                        return "status_led.states must be an object"
                    for st_name, st_cfg in sts.items():
                        if st_cfg is None:
                            continue
                        if not isinstance(st_cfg, dict):
                            return "status_led.states.%s must be an object" % st_name
                        col = st_cfg.get("color")
                        if col is not None:
                            if (not isinstance(col, list) or len(col) != 3
                                    or not all(isinstance(x, int) and not isinstance(x, bool)
                                               and 0 <= x <= 255 for x in col)):
                                return "status_led.states.%s.color must be [r,g,b] 0..255" % st_name
                        n = st_cfg.get("n")
                        if n is not None:
                            if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= 10:
                                return "status_led.states.%s.n must be int 0..10" % st_name
            br = obj.get("brightness")
            if br is not None:
                if not isinstance(br, dict):
                    return "brightness must be an object"
                if "standard" in br and br["standard"] is not None and not _unit(br["standard"]):
                    return "brightness.standard must be 0..1"
                if "hdr" in br and br["hdr"] is not None and not _unit(br["hdr"]):
                    return "brightness.hdr must be 0..1"
            sc_ov = obj.get("scenes")
            if sc_ov is not None:
                if not isinstance(sc_ov, dict):
                    return "scenes must be an object"
                for sname, scfg in sc_ov.items():
                    if scfg is None:
                        continue
                    if not isinstance(scfg, dict):
                        return "scenes.%s must be an object" % sname
                    if "brightness" in scfg and scfg["brightness"] is not None and not _unit(scfg["brightness"]):
                        return "scenes.%s.brightness must be 0..1 or null" % sname
                    if "hdr" in scfg and scfg["hdr"] is not None and not _unit(scfg["hdr"]):
                        return "scenes.%s.hdr must be 0..1 or null" % sname
                    ck = scfg.get("clock")
                    if ck is not None:
                        if not isinstance(ck, dict):
                            return "scenes.%s.clock must be an object or null" % sname
                        import ov_clock
                        err = ov_clock.validate_settings(ck)
                        if err:
                            return "scenes.%s.%s" % (sname, err)
                        ov_clock.ClockOverlay(self.cfg, ck)
                    mq = scfg.get("marquee")
                    if mq is not None:
                        if not isinstance(mq, dict):
                            return "scenes.%s.marquee must be an object or null" % sname
                        import ov_marquee
                        err = ov_marquee.validate_settings(mq)
                        if err:
                            return "scenes.%s.%s" % (sname, err)
                    pr = scfg.get("params")
                    if pr is not None:
                        if not isinstance(pr, dict):
                            return "scenes.%s.params must be an object or null" % sname
                        # option type "text": a string no longer than its max_len
                        text_lim = {}
                        for o in (scenes.SCENES.get(sname) or {}).get("options") or ():
                            if o.get("type") == "text":
                                text_lim[o.get("key")] = o.get("max_len", 200)
                        for pk, pv in pr.items():
                            if not isinstance(pk, str) or not pk:
                                return "scenes.%s.params keys must be strings" % sname
                            if pk in text_lim and pv is not None and (
                                    not isinstance(pv, str) or len(pv) > text_lim[pk]):
                                return "scenes.%s.params.%s must be a string of at most %d characters" % (
                                    sname, pk, text_lim[pk])
                            if pv is None or isinstance(pv, (bool, int, float, str)):
                                continue
                            if (isinstance(pv, list) and len(pv) == 3
                                    and all(isinstance(x, int) and not isinstance(x, bool)
                                            and 0 <= x <= 255 for x in pv)):
                                continue
                            return "scenes.%s.params.%s invalid value" % (sname, pk)
            ori = obj.get("orientation")
            if ori is not None:
                if not isinstance(ori, dict):
                    return "orientation must be an object"
                for k in ("invert_x", "invert_y", "landscape"):
                    if k in ori and not isinstance(ori[k], bool):
                        return "orientation.%s must be a boolean" % k
            err = self._validate_overlays(c.get("overlays"))
            if err:
                return err
        except Exception as e:
            return "%s: %s" % (e.__class__.__name__, e)
        return None

    def _apply_config(self, config, source_path=None):
        try:
            self._apply_config_unsafe(config)
        except Exception as e:
            print("[coord] config could not be applied (%s); using defaults" % e)
            self._apply_config_unsafe(dict(DEFAULTS))
        self.config_hash = file_hash(source_path if source_path is not None else self.config_path)

    def _apply_config_unsafe(self, config):
        self._warn_legacy(config)
        self.config = config
        self.fade_ms = max(0, int(config.get("fade_ms", 800)))
        self.low_heap = int(config.get("low_heap_kb", 600)) * 1024
        if IS_MICROPYTHON:
            total = gc.mem_free() + gc.mem_alloc()
            if self.low_heap >= total // 2:
                print("[coord] low_heap_kb %d is too high for a %d KB heap; safety valve off"
                      % (self.low_heap // 1024, total // 1024))
                self.low_heap = 0
        prev = self.selection
        self.selection = resolve_selection(config)
        if self.selection != prev:
            self.failed_until.pop(self.selection, None)
            self._recovering_error = False
            if self.selection != "screen":
                self.http_image = None
        d = config.get("dim", 1.0)
        self._base_dim = float(d) if _unit(d) else 1.0
        if not self._booted:
            self._dim_from = self._dim_to = self.out.dim = self._wanted_dim()
            self._dim_ms = 0
        else:
            self._set_dim_target(self._wanted_dim(), self.fade_ms)
        now = ticks_ms()
        ori = config.get("orientation")
        if isinstance(ori, dict):
            self._cfg_orient = (
                bool(ori.get("invert_x", False)),
                bool(ori.get("invert_y", False)),
                bool(ori.get("landscape", False)),
            )
        else:
            self._cfg_orient = (False, False, False)
        preview_active = self._orient_preview is not None and ticks_diff(now, self._orient_preview[3]) < 0
        if preview_active:
            target_ori = self._orient_preview[:3]
        else:
            self._orient_preview = None
            target_ori = self._cfg_orient
        self._apply_orientation(target_ori[0], target_ori[1], target_ori[2], restart=True, rebuild_overlays=False)
        self._rebuild_overlays(now, show_orient=preview_active)
        sled = config.get("status_led")
        lv = sled.get("level") if isinstance(sled, dict) else None
        if lv is None:
            lv = config.get("status_led_level")
        self.led.level = float(lv) if _unit(lv) else lumitron_led.DEFAULT_LEVEL
        self.led.configure(sled.get("states") if isinstance(sled, dict) else None)
        br = config.get("brightness")
        if isinstance(br, dict):
            st = br.get("standard")
            hd = br.get("hdr")
            self.brightness_standard = float(st) if _unit(st) else DEFAULT_BRIGHTNESS_STANDARD
            self.brightness_hdr = float(hd) if _unit(hd) else DEFAULT_BRIGHTNESS_HDR
        else:
            self.brightness_standard = DEFAULT_BRIGHTNESS_STANDARD
            self.brightness_hdr = DEFAULT_BRIGHTNESS_HDR
        sc_map = {}
        sc_params = {}
        raw_sc = config.get("scenes")
        if isinstance(raw_sc, dict):
            for sname, scfg in raw_sc.items():
                if isinstance(scfg, dict):
                    sb = scfg.get("brightness")
                    sh = scfg.get("hdr")
                    sc_map[sname] = {
                        "brightness": float(sb) if _unit(sb) else None,
                        "hdr": float(sh) if _unit(sh) else None,
                    }
                    pr = scfg.get("params")
                    if isinstance(pr, dict):
                        clean = {k: v for k, v in pr.items() if isinstance(k, str) and v is not None}
                        if clean:
                            sc_params[sname] = clean
        old_cur_params = self.scene_params.get(self.current) if self.current else None
        self.scene_brightness = sc_map
        self.scene_params = sc_params
        self._sync_output_brightness()
        if (self.current is not None and self.current_ctx is not None
                and old_cur_params != sc_params.get(self.current)):
            reg = scenes.SCENES.get(self.current) or {}
            merged = dict(reg.get("params") or {})
            sp = sc_params.get(self.current)
            if sp:
                merged.update(sp)
            self.current_ctx.params.clear()
            self.current_ctx.params.update(merged)

    def _rebuild_overlays(self, now=None, show_orient=None):
        """Rebuild all overlays for the current config and (cols, rows), keeping active leases and badges."""
        now = ticks_ms() if now is None else now
        if show_orient is None:
            show_orient = self._find_overlay("orientation") is not None
        prev_mq = self._find_overlay("marquee")
        if prev_mq is not None and (prev_mq.cols != self.cfg["cols"] or prev_mq.rows != self.cfg["rows"]):
            prev_mq = None  # dimensions changed: rebuild marquee buffers from scratch
        self.out.overlays = []
        ov_conf = self._overlay_conf()
        self._setup_overlays(ov_conf.get("clock"), ov_conf.get("marquee"), prev_mq=prev_mq)
        pic = sys.modules.get("lumitron_picture")
        if pic is not None:
            pic.keep_badge(self)    # a lit share-code badge survives the overlay/dimension rebuild
        if self._pin_ov is not None:
            if self._pin_ov.cols != self.cfg["cols"] or self._pin_ov.rows != self.cfg["rows"]:
                import ov_pin
                self._pin_ov = ov_pin.PinOverlay(self.cfg, self._pin_ov.pin)
            self.out.overlays.append(self._pin_ov)
            for hide_name in ("clock", "marquee"):
                ov = self._find_overlay(hide_name)
                if ov is not None:
                    ov.visible = False
        for name in list(self._ov_leases):   # live PC overlay leases stay on top
            show, until = self._ov_leases[name]
            if ticks_diff(now, until) >= 0 or not self._show_overlay(name, show):
                del self._ov_leases[name]
        if show_orient:
            self._set_orient_overlay(True)

    def _set_orient_overlay(self, show):
        ov = self._find_overlay("orientation")
        if show:
            if ov is not None and (ov.cols != self.cfg["cols"] or ov.rows != self.cfg["rows"]):
                self.out.overlays.remove(ov)
                ov = None
            if ov is None:
                import ov_orient
                self.out.overlays.append(ov_orient.OrientOverlay(self.cfg))
            else:
                ov.visible = True
        else:
            while ov is not None:
                self.out.overlays.remove(ov)
                ov = self._find_overlay("orientation")

    def _apply_orientation(self, inv_x, inv_y, landscape=False, restart=True, rebuild_overlays=True):
        want = (bool(inv_x), bool(inv_y), bool(landscape))
        if want == self._orient:
            return False
        dims_changed = want[2] != self._orient[2]
        self._orient = want
        cols, rows = devices.effective_dims(self.cfg, want[2])
        self.cfg["cols"], self.cfg["rows"] = cols, rows
        self.idx_flat = devices.build_index_table(self.cfg, want[0], want[1], want[2])
        self.out.set_index_table(self.idx_flat, cols, rows)
        if dims_changed:
            if hasattr(self.np, "set_layout"):
                self.np.set_layout(want[2])
            if self.control is not None:
                self.control.refresh_pong()
            self.http_image = None
            if rebuild_overlays:
                self._rebuild_overlays()
        if restart and self.current is not None:
            if (self.current_entry is not None and self.current_entry.get("leased")
                    and self.pending is None
                    and scenes.supports_orientation(self.current, want[2])):
                rem_s = 1.0
                if self._dur is not None:
                    rem_ms = self._dur - ticks_diff(ticks_ms(), self._t0)
                    if rem_ms > 1000:
                        rem_s = rem_ms / 1000.0
                e = make_entry(self.current, rem_s, self.current_entry.get("params"))
                if e is not None:
                    e["leased"] = True
                    self.pending = e
            self.switch_to = "orient"
            self._wake.set()
        return True

    def set_preview(self, invert_x=None, invert_y=None, show_orientation=True, for_s=None, landscape=None):
        """Orientation preview lease: applies invert_x/invert_y/landscape + orientation overlay;
        reverts to the config orientation on expiry or when show_orientation is False."""
        if not show_orientation:
            self._orient_preview = None
            self._set_orient_overlay(False)
            self._apply_orientation(self._cfg_orient[0], self._cfg_orient[1], self._cfg_orient[2], restart=True)
            return {
                "orientation": {"invert_x": self._orient[0], "invert_y": self._orient[1],
                                "landscape": self._orient[2]},
                "show_orientation": False,
            }
        inv_x = self._orient[0] if invert_x is None else bool(invert_x)
        inv_y = self._orient[1] if invert_y is None else bool(invert_y)
        land = self._orient[2] if landscape is None else bool(landscape)
        dur = DEFAULT_PREVIEW_S if for_s is None else float(for_s)
        self._orient_preview = (inv_x, inv_y, land, ticks_add(ticks_ms(), int(dur * 1000)))
        self._apply_orientation(inv_x, inv_y, land, restart=True)
        self._set_orient_overlay(True)
        return {
            "orientation": {"invert_x": self._orient[0], "invert_y": self._orient[1],
                            "landscape": self._orient[2]},
            "show_orientation": True,
        }

    def _scene_brightness(self, name):
        """Return the effective (rel, hdr_rel) for scene `name`.

        The global `brightness.standard` / `brightness.hdr` is a master dimmer: a scene's own
        `scenes.<name>.brightness` / `.hdr` is relative to it (null/absent = 1.0, i.e. 100 % of
        global), so effective = per-scene x global. At global 1.0 a per-scene value applies
        as-is, exactly as before the master dimmer."""
        ov = self.scene_brightness.get(name)
        rel = ov.get("brightness") if isinstance(ov, dict) else None
        hdr = ov.get("hdr") if isinstance(ov, dict) else None
        rel = 1.0 if rel is None else rel
        hdr = 1.0 if hdr is None else hdr
        return rel * self.brightness_standard, hdr * self.brightness_hdr

    def _sync_output_brightness(self, name=None):
        sc = name if name is not None else (self.current or self.selection)
        rel, hdr = self._scene_brightness(sc)
        self.out.rel = rel
        self.out.hdr_rel = hdr
        self.out.ov_master = self.brightness_standard  # overlays (clock, ...) follow global only

    def apply_pushed_config(self, obj, source_path=None):
        """Apply a validated config pushed over TCP. Brightness/dim/overlays/LED apply live
        without restarting the running scene; selection changes switch immediately."""
        prev_sel = self.selection
        self._apply_config(obj, source_path)
        self.led.flash("config")
        if (self.selection != prev_sel and self.current is not None
                and not (self.current_entry is not None and self.current_entry.get("leased"))):
            self.switch_to = self.selection
            self._wake.set()

    def read_config_doc(self):
        """Return (config_dict, config_hash) for the persisted lumitron.json (or {} if absent)."""
        path = self.config_path
        src = path
        try:
            with open(src) as f:
                obj = json.load(f)
        except OSError:
            legacy = _legacy_config_path(path)
            obj = None
            if legacy:
                try:
                    with open(legacy) as f:
                        obj = json.load(f)
                    src = legacy
                except Exception:
                    obj = None
        except Exception:
            obj = None
        if not isinstance(obj, dict):
            return {}, self.config_hash
        return obj, self.config_hash

    def write_config_doc(self, obj):
        """Validate, atomically persist `obj` to lumitron.json, and apply live. Raises ValueError on bad config."""
        err = self.validate_config(obj)
        if err:
            raise ValueError("invalid config: %s" % err)
        raw = json.dumps(obj).encode()
        if len(raw) > 16384:
            raise ValueError("config too large")
        path = self.config_path
        tmp = path + ".tmp"
        dr = getattr(self.out.np, "drain_sync", None)
        if dr is not None:
            dr()
        try:
            with open(tmp, "wb") as f:
                f.write(raw)
            try:
                os.rename(tmp, path)
            except OSError:
                try:
                    os.remove(path)
                except OSError:
                    pass
                os.rename(tmp, path)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        self.apply_pushed_config(obj, path)
        return self.config_hash

    def set_pin_overlay(self, pin):
        """Show a 4-digit pairing PIN overlay (string) or clear it (None)."""
        if pin is None:
            if self._pin_ov is not None:
                while self._pin_ov in self.out.overlays:
                    self.out.overlays.remove(self._pin_ov)
                self._pin_ov = None
                self._restore_overlay("clock")
                self._restore_overlay("marquee")
            return
        import ov_pin
        if self._pin_ov is not None:
            while self._pin_ov in self.out.overlays:
                self.out.overlays.remove(self._pin_ov)
        self._pin_ov = ov_pin.PinOverlay(self.cfg, pin)
        for hide_name in ("clock", "marquee"):
            ov = self._find_overlay(hide_name)
            if ov is not None:
                ov.visible = False
        self.out.overlays.append(self._pin_ov)

    def pc_connected(self, now=None):
        """True while a PC control request arrived within PC_LINK_MS."""
        c = self.control
        t = c.last_pc_ms if c is not None else None
        if t is None or t == self._pc_expired:
            return False
        now = ticks_ms() if now is None else now
        if ticks_diff(now, t) < PC_LINK_MS:
            return True
        self._pc_expired = t
        return False

    def lease_info(self):
        """Active PC play/dim lease summary for the phone UI, or None when no lease is held."""
        sc = None
        if self.pending is not None and self.pending.get("leased"):
            sc = self.pending.get("scene")
        elif self.current_entry is not None and self.current_entry.get("leased"):
            sc = self.current_entry.get("scene")
        if sc == "picture":
            sc = None
        dim = round(self._dim_lease[0], 3) if self._dim_lease is not None else None
        if sc is None and dim is None:
            return None
        return {"scene": sc, "dim": dim}

    def set_phone_override(self, active):
        """Latch or clear phone override. When active, releases current PC leases and suppresses
        automatic PC lease renewals until PC presence changes, PC resumes, or the phone clears it."""
        active = bool(active)
        self.phone_override = active
        if active:
            self._override_presence = self.control.presence if self.control is not None else None
            self.request_release()
            if self._dim_lease is not None:
                self._dim_lease = None
                self._set_dim_target(self._wanted_dim(), self.fade_ms)
            for name in list(self._ov_leases):
                del self._ov_leases[name]
                self._restore_overlay(name)
        else:
            self._override_presence = None

    def clear_phone_override(self):
        if self.phone_override:
            self.phone_override = False
            self._override_presence = None

    def set_http_image(self, raw_rgb, override=False):
        """Store a raw cols*rows*3 sRGB image (top row first) for demo_screenshot and activate `screen`."""
        need = self.cfg["cols"] * self.cfg["rows"] * 3
        if not isinstance(raw_rgb, (bytes, bytearray)) or len(raw_rgb) != need:
            raise ValueError("image must be %d bytes (%dx%d RGB)" % (need, self.cfg["cols"], self.cfg["rows"]))
        if override:
            self.set_phone_override(True)
        self._http_img_seq += 1
        self.http_image = (bytes(raw_rgb), self._http_img_seq)
        if self.current != "screen":
            self.request_scene("screen", None)
        return self._http_img_seq

    def _overlay_conf(self):
        """Overlay config from selection.overlays or top-level overlays."""
        sel = self.config.get("selection")
        if isinstance(sel, dict) and isinstance(sel.get("overlays"), dict):
            return sel["overlays"]
        conf = self.config.get("overlays")
        return conf if isinstance(conf, dict) else {}

    def _ov_options(self, key, scene=None):
        """Effective overlay options (`clock` or `marquee`) for `scene`: scenes.<scene>.<key>
        replaces selection.overlays.<key> (no key merge). Visibility stays global."""
        sc = scene if scene is not None else (self.current or self.selection)
        sc_cfg = self.config.get("scenes")
        own = sc_cfg.get(sc) if isinstance(sc_cfg, dict) else None
        own = own.get(key) if isinstance(own, dict) else None
        if isinstance(own, dict):
            return own
        glob = self._overlay_conf().get(key)
        return glob if isinstance(glob, dict) else {}

    def _clock_options(self, scene=None):
        return self._ov_options("clock", scene)

    def _ensure_marquee_link(self, want):
        if want:
            if self._marquee_link is None and self.current != "marquee":
                import lumitron_marquee_link
                self._marquee_link = lumitron_marquee_link.MarqueeReceiver()
            return self._marquee_link
        if self._marquee_link is not None:
            self._marquee_link.close()
            self._marquee_link = None
        return None

    def _new_clock(self, settings, from_config=True):
        import ov_clock
        ov = ov_clock.ClockOverlay(self.cfg, settings)
        ov.src = settings if from_config else None   # None: a PC cfg, not followed on scene starts
        return ov

    def _new_marquee(self, settings, from_config=True):
        import ov_marquee
        link = self._ensure_marquee_link(True)
        ov = ov_marquee.MarqueeOverlay(self.cfg, settings, link=link)
        ov.src = settings if from_config else None
        return ov

    def _setup_overlays(self, clock, marquee=None, prev_mq=None):
        """Overlays persist across scenes (Output keeps them through reset_scene). `clock` /
        `marquee` are global switches: None / False = off, else the scene's options."""
        if clock is not None and clock is not False:
            import ov_clock
            if ov_clock.supported(self.cfg):
                settings = self._clock_options()
                self.out.overlays.append(self._new_clock(settings))
                print("[coord] clock overlay on (%s)" % (settings or "defaults"))
            else:
                print("[coord] clock overlay skipped: 21-column panels only")
        if marquee is not None and marquee is not False:
            import ov_marquee
            if ov_marquee.supported(self.cfg):
                settings = self._ov_options("marquee")
                if prev_mq is not None:
                    prev_mq.link = prev_mq.sc.link = self._ensure_marquee_link(True)
                    prev_mq.update(settings)
                    prev_mq.src = settings
                    prev_mq.visible = True
                    self.out.overlays.append(prev_mq)
                else:
                    self.out.overlays.append(self._new_marquee(settings))
                print("[coord] marquee overlay on (%s)" % (settings or "defaults"))
        else:
            self._ensure_marquee_link(False)

    def _sync_clock(self, scene):
        """A scene starts: rebuild/update config overlays when this scene's options differ
        (keeps visibility, feed, and marquee playback position)."""
        ov = self._find_overlay("clock")
        if ov is not None and getattr(ov, "src", None) is not None:
            want = self._clock_options(scene)
            if want != ov.src:
                new = self._new_clock(want)
                new.visible = ov.visible
                ovs = self.out.overlays
                ovs[ovs.index(ov)] = new
        mq = self._find_overlay("marquee")
        if mq is not None and getattr(mq, "src", None) is not None:
            want = self._ov_options("marquee", scene)
            if want != mq.src:
                mq.update(want)
                mq.src = want

    # --- boot ---------------------------------------------------------------------
    async def boot(self):
        print("[coord] %s %dx%d | selection %s | fade %d ms | %s flush | rail %s | heap %s | exec %s"
              % (self.cfg["profile"], self.cfg["cols"], self.cfg["rows"], self.selection,
                 self.fade_ms, self.out.kernel, self.power.rail,
                 gc.mem_free() if IS_MICROPYTHON else "-", exec_heap_largest()))
        self._tasks.append(asyncio.create_task(self.led.run(self.led_states)))
        if self.resets:
            print("[coord] resumed after %d safety soft reset(s)" % self.resets)
        _feed_wdt()  # the trial watchdog runs before _housekeeping starts feeding it
        if self.config.get("wifi", True):
            ctx = self._ctx("CONNECTING", 30, {})
            self.out.reset_scene(0.25)
            self.out.level = 1.0
            if await self.net.connect(ctx):
                _feed_wdt()
                await self.net.sync_time()
            _feed_wdt()
            self.out.blank()
            self._tasks.append(asyncio.create_task(self.net.maintain()))
        if self.config.get("control", True):
            import lumitron_control
            self.control = lumitron_control.Control(self)
            await self.control.start()
            if self.config.get("http", True):
                try:
                    import lumitron_mdns
                    self.mdns = lumitron_mdns.MdnsResponder(self.cfg, self.net)
                    await self.mdns.start()
                except Exception as e:
                    print("[coord] mDNS unavailable: %s" % e)
                try:
                    import lumitron_http
                    port_env = _env("LUMITRON_HTTP_PORT")
                    port = int(port_env) if port_env else lumitron_http.HTTP_PORT
                    self.http = lumitron_http.HttpServer(self, port=port)
                    await self.http.start()
                except Exception as e:
                    print("[coord] HTTP remote unavailable: %s" % e)
        self._tasks.append(asyncio.create_task(self._housekeeping()))
        if self.ota is not None:
            self._tasks.append(asyncio.create_task(self.ota.run()))
        else:
            self._tasks.append(asyncio.create_task(self._no_updater()))
        self._booted = True

    async def _no_updater(self):
        """On trial without a working updater nothing would ever commit or roll back: use up the boot."""
        await sleep_ms(90000)
        sb = sys.modules.get("slotboot")
        st = sb.load_state() if sb is not None and IS_MICROPYTHON else None
        if st and st.get("trials_left") is not None:
            print("[coord] on trial with a broken updater: restarting")
            self.diag.mark_restart("trial")
            machine.reset()

    def _ctx(self, title, frame_ms, params):
        if hasattr(self.np, "title"):
            self.np.title = title
        ctx = Ctx(self.cfg, self.out, self.np, title, frame_ms, params, self.idx_flat)
        ctx.coordinated = True
        ctx.get_image = lambda: self.http_image
        return ctx

    # --- selection ----------------------------------------------------------------
    def _playable(self, entry, now):
        if not scenes.supports_orientation(entry["scene"], self._orient[2]):
            return False
        until = self.failed_until.get(entry["scene"])
        if until is not None and ticks_diff(now, until) < 0:
            return False
        return True

    def _random_entry(self, now):
        """One round of the "random" selection: another playable scene from scenes.random_pool(), played for the
        random scene's `duration` param. Not a lease: commands and config pushes treat it as the selection."""
        pool = [n for n in scenes.random_pool(self._orient[2])
                if n != self._random_last and self._playable({"scene": n}, now)]
        if not pool:
            return None
        import random
        name = pool[random.getrandbits(16) % len(pool)]
        dur = (self.scene_params.get(scenes.RANDOM_SCENE) or {}).get("duration", scenes.RANDOM_DEFAULT_S)
        if not isinstance(dur, (int, float)) or isinstance(dur, bool):
            dur = scenes.RANDOM_DEFAULT_S
        e = make_entry(name, max(5.0, min(3600.0, float(dur))), self.scene_params.get(name))
        e["leased"] = False
        e["random"] = True
        self._random_last = name
        return e

    def _next_entry(self):
        now = ticks_ms()
        if self.pending is not None:
            e = self.pending
            self.pending = None
            if e["scene"] == scenes.RANDOM_SCENE:
                e = self._random_entry(now)
            if e is not None and self._playable(e, now):
                self.random_round = bool(e.get("random"))
                return e
        if self.selection == scenes.RANDOM_SCENE:
            e = self._random_entry(now)
        else:
            e = make_entry(self.selection, params=self.scene_params.get(self.selection))
        if e is not None and self._playable(e, now):
            self.random_round = bool(e.get("random"))
            return e
        self.random_round = False
        # Incompatible orientation: blank backdrop during preview, else landscape fallback
        if not scenes.supports_orientation(self.selection, self._orient[2]) and self._orient_preview is None:
            fb_l = make_entry(scenes.LANDSCAPE_FALLBACK, params=self.scene_params.get(scenes.LANDSCAPE_FALLBACK))
            if fb_l is not None and self._playable(fb_l, now):
                fb_l["fallback"] = True
                return fb_l
        # Selected scene is failing (or incompatible during preview): fall back to blank
        fb = make_entry("blank")
        if fb is not None and self._playable(fb, now):
            fb["fallback"] = True
            return fb
        return None

    def pending_scene(self):
        """Scene name currently being switched to (queued, fading out, or awaiting first frame), or None."""
        if self.pending is not None:
            return self.pending["scene"]
        sw = self.switch_to
        if sw is not None:
            if sw in scenes.SCENES:
                return sw
            if sw == "release":
                return self.selection
            if sw == "orient":
                return self.current or self.selection
            if sw == "reload":
                return self.selection if self.selection != self.current else None
        if self._fading_out:
            if self._fade_target is not None:
                return self._fade_target
            if self.current_entry is not None and self.current_entry.get("leased"):
                return self.selection
        return self._starting

    def _stopping(self):
        return self.stop_at is not None and ticks_diff(ticks_ms(), self.stop_at) >= 0

    async def run(self):
        try:
            await self.boot()
            while not self._stopping():
                if self._reload:
                    self._reload = False
                    loaded, loaded_path = load_config_with_path(self.config_path)
                    self._apply_config(loaded, loaded_path)
                    print("[coord] config reloaded: selection=%s" % self.selection)
                    self.led.flash("config")
                if self.maintenance is not None:
                    await self._maintain()
                    continue
                entry = self._next_entry()
                self._idle = entry is None
                if entry is None:
                    # Nothing playable (selected scene failing): stay dark until retry or command
                    self.out.blank()
                    await wait_event(self._wake, 1000)
                    continue
                await self.play(entry)
                await self._check_heap()
        finally:
            for t in self._tasks:
                t.cancel()
            if self.http is not None:
                self.http.close()
            if self.mdns is not None:
                self.mdns.close()
            if self.control is not None:
                self.control.close()
            self._ensure_marquee_link(False)

    # --- one scene -------------------------------------------------------------------
    def _record_error(self, name, err):
        if isinstance(err, str):
            msg = err
        else:
            s = str(err)
            msg = ("%s: %s" % (err.__class__.__name__, s)) if s else err.__class__.__name__
        self.scene_error = {"scene": str(name), "error": msg[:160]}
        self._recovering_error = True

    async def play(self, entry):
        name = entry["scene"]
        clear_err = (not entry.get("fallback")) and (not self._recovering_error)
        self._recovering_error = False
        self.switch_to = None
        self._starting = name
        self.diag.note_scene(name, "load")  # a restart from here on names this scene
        before = set(sys.modules)
        gc.collect()
        free0 = gc.mem_free() if IS_MICROPYTHON else 0
        t_load = ticks_ms()
        try:
            mod = __import__(entry["module"])
        except Exception as e:
            print("[coord] scene '%s' failed to load:" % name)
            print_exc(e)
            self._starting = None
            self._record_error(name, e)
            self._fail(name)
            self._unload(before)
            return

        self.diag.note_scene(name, "start")
        reg = scenes.SCENES.get(name) or {}
        self.out.reset_scene(reg.get("max_brightness", getattr(mod, "BRIGHTNESS", 0.30)))
        self._sync_output_brightness(name)
        self._sync_clock(name)
        self.out.level = 0.0
        # A scene may hide overlays it makes redundant (the big clock hides the small one);
        # kept apart from the overlays' own visibility (PC commands / leases)
        self.out.scene_hidden = tuple(getattr(mod, "HIDE_OVERLAYS", ()))
        if name == "marquee":
            self._ensure_marquee_link(False)  # let legacy full-screen marquee scene bind UDP 5011
        ctx = self._ctx(getattr(mod, "TITLE", name), getattr(mod, "FRAME_MS", 40), entry["params"])

        def _on_first_frame():
            self._starting = None
            self.scene_seq += 1
            self.diag.note_scene(name, "play")
            if clear_err:
                self.scene_error = None

        ctx._on_first_frame = _on_first_frame
        self.current = name
        self.current_entry = entry
        self.current_ctx = ctx
        self.plays += 1
        dur_s = entry.get("for_s")
        tag = ("random %ds" if entry.get("random") else "lease %ds") % int(dur_s) if dur_s is not None else "forever"
        print("[coord] > %s (%s, loaded in %d ms%s)" % (
            name, tag, ticks_diff(ticks_ms(), t_load),
            (", %d KB" % ((free0 - gc.mem_free()) // 1024)) if IS_MICROPYTHON else ""))

        failed = [False, None]
        task = asyncio.create_task(self._guard(mod, ctx, name, failed))
        self._dur = int(dur_s * 1000) if dur_s is not None else None
        fade_in = self.fade_ms if (self._dur is None or self.fade_ms * 2 <= self._dur) else self._dur // 2
        out_len = fade_in
        out_from = 1.0
        end = 0
        self._fading_out = False
        self._t0 = ticks_ms()
        self._wake.clear()
        try:
            while not task.done():
                now = ticks_ms()
                el = ticks_diff(now, self._t0)
                if not self._fading_out:
                    early = self.switch_to is not None or self._stopping() or self.maintenance is not None
                    dur = self._dur
                    expired = dur is not None and el >= dur - out_len
                    if early or expired:
                        self._fading_out = True
                        if self.pending is not None:
                            self._fade_target = self.pending["scene"]
                        elif self.switch_to in scenes.SCENES:
                            self._fade_target = self.switch_to
                        elif self.switch_to in ("release", "reload") or expired:
                            self._fade_target = self.selection
                        else:
                            self._fade_target = None
                        self.switch_to = None
                        out_from = self.out.level if early else 1.0
                        out_len = int(self.fade_ms * out_from) if early else max(0, dur - el)
                        end = el + out_len
                if self._fading_out:
                    if el >= end:
                        break
                    lv = out_from * (end - el) / out_len if out_len > 0 else 0.0
                elif fade_in > 0 and el < fade_in:
                    lv = el / fade_in
                else:
                    self.out.level = 1.0
                    wait = 1000
                    if self._dur is not None:
                        wait = min(wait, self._dur - out_len - el)
                    if self.stop_at is not None:
                        wait = min(wait, ticks_diff(self.stop_at, now))
                    await wait_event(self._wake, wait)
                    continue
                self.out.level = 0.0 if lv < 0.0 else (1.0 if lv > 1.0 else lv)
                await sleep_ms(TICK_MS)
        finally:
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
            self.out.level = 0.0
            self.out.blank()
            self.out.scene_hidden = ()
            self.current = None
            self.current_entry = None
            self.current_ctx = None
            self._starting = None
            self._fade_target = None
            self._dur = None
            self._fading_out = False
            if name == "marquee":
                mq = self._find_overlay("marquee")
                if mq is not None:
                    mq.link = mq.sc.link = self._ensure_marquee_link(True)
        if failed[0]:
            self._record_error(name, failed[1] or "scene crashed")
            self._fail(name)
        mod = None
        ctx = None
        task = None
        self._unload(before)

    async def _guard(self, mod, ctx, name, failed):
        try:
            await mod.run(ctx)
            print("[coord] scene '%s' returned" % name)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print("[coord] scene '%s' crashed:" % name)
            print_exc(e)
            failed[0] = True
            failed[1] = e
        finally:
            self._wake.set()

    def _fail(self, name):
        self.failed_until[name] = ticks_add(ticks_ms(), SKIP_FAILED_S * 1000)

    def _prune_failed(self, now):
        """Failed scenes whose skip time is over: playable again (and no ticks wrap later)."""
        for name in list(self.failed_until):
            if ticks_diff(now, self.failed_until[name]) >= 0:
                del self.failed_until[name]

    def _unload(self, before):
        for m in list(sys.modules):
            if m not in before and m not in KEEP_MODULES and m not in KEEP_NATIVE:
                del sys.modules[m]
        gc.collect()

    async def _check_heap(self):
        if not IS_MICROPYTHON:
            return
        r = 1
        while True:
            free = gc.mem_free()
            ex = exec_heap_largest()
            low = self.low_heap and free < self.low_heap
            low_exec = ex is not None and ex < (LOW_EXEC_KB << 10)
            if r:
                print("[coord] heap %dK exec %s" % (free >> 10, "?" if ex is None else ex >> 10))
                if low_exec and not low:
                    r = 0
                    gc.collect()
                    await sleep_ms(100)
                    continue
            break
        if low or low_exec:
            why = "%s %dk" % (("heap", free >> 10) if low else ("exec", ex >> 10))
            print("[coord] %s low" % why)
            save_resume({"resets": self.resets + 1})
            self.diag.mark_restart(why)
            self.out.blank()
            await sleep_ms(100)  # let the log reach USB before the reset
            self.led.off()       # after the await: the LED task cannot relight it now
            # Hard reset rather than soft_reset: this is a full recovery restart, RTC memory survives it,
            # and soft_reset resets slotboot._wdt to None while leaving the ESP32 hardware WDT running unfed.
            machine.reset()

    # --- background: power rail, master dim, leases -----------------------------------
    def _set_dim_target(self, level, fade_ms):
        level = 0.0 if level < 0.0 else (1.0 if level > 1.0 else level)
        if level == self._dim_to:
            return
        self._dim_from = self.out.dim
        self._dim_to = level
        self._dim_t0 = ticks_ms()
        self._dim_ms = max(0, int(fade_ms))
        self._hk_wake.set()

    def _wanted_dim(self):
        if self._dim_lease is not None:
            return self._dim_lease[0]
        if self.manual_dim is not None:
            return self.manual_dim
        return self._base_dim

    async def _housekeeping(self):
        while True:
            now = ticks_ms()
            try:
                if ticks_diff(now, self._wdt_t) >= WDT_FEED_MS:
                    self._wdt_t = now
                    _feed_wdt()
                self.diag.tick(now)
                if self.button.poll(now) and self.skip_random(now):
                    print("[coord] button: next random scene")
                # Power rail (sense pin) even when no scene is presenting
                self.power.poll()
                if self.failed_until:
                    self._prune_failed(now)
                self._expire_leases(now)
                # Master dim
                want = self._wanted_dim()
                if want != self._dim_to:
                    self._set_dim_target(want, self.fade_ms)
                if self.out.dim != self._dim_to:
                    el = ticks_diff(now, self._dim_t0)
                    if self._dim_ms <= 0 or el >= self._dim_ms:
                        self.out.dim = self._dim_to
                    else:
                        self.out.dim = self._dim_from + (self._dim_to - self._dim_from) * el / self._dim_ms
            except Exception as e:  # housekeeping must never die
                print("[coord] housekeeping error:")
                print_exc(e)
            if self.out.dim != self._dim_to or self.button._raw != self.button._down:
                await sleep_ms(TICK_MS)
            else:
                await wait_event(self._hk_wake, 150)

    # --- status LED ---------------------------------------------------------------------
    def led_states(self, now):
        """Active status-LED states: solid base (error > ok_pc > ok) + intermittent pulses
        (wifi, time, usb, boot)."""
        s = []
        if self.maintenance is not None:
            s.append("updating")
        if self._idle or self.scene_error is not None or self.selection in self.failed_until:
            s.append("error")
        if self.ota is not None:
            s.extend(self.ota.led_states())
        c = self.control
        t = c.last_pc_ms if c is not None else None
        if t is not None and t != self._pc_expired:
            if ticks_diff(now, t) < PC_LINK_MS:
                s.append("ok_pc")
            else:
                self._pc_expired = t  # stays stale even when ticks wrap around
        s.append("ok")
        if self.config.get("wifi", True) and lumitron_net.WIFI_SSID and not self.net.is_connected():
            s.append("wifi")
        if not lumitron_time.time_valid():
            s.append("time")
        if self.power.rail == "usb":
            s.append("usb")
        if not self._booted:
            s.append("boot")
        return s

    def set_led(self, rgb, pattern=("solid",), for_s=None):
        """PC override of the status LED (rgb None clears it)."""
        self.led.set_override(rgb, pattern, lumitron_led.OVERRIDE_DEFAULT_S if for_s is None else for_s)

    # --- commands (lumitron_control calls these) -----------------------------------------
    def scene_names(self):
        return [n for n in scenes.SCENES if _selectable(n)]

    def overlay_states(self):
        return {getattr(o, "name", "?"): o.visible for o in self.out.overlays}

    def clock_state(self):
        """The options the clock is drawn with now (after the scene's own options and leases),
        for the state reply; None without a clock."""
        ov = self._find_overlay("clock")
        if ov is None:
            return None
        return {"layout": ov.layout, "anchor": ov.anchor, "blocking": ov.blocking,
                "opacity": int(ov.opacity + 0.5)}

    def time_valid(self):
        return lumitron_time.time_valid()

    def request_release(self):
        """End any active or pending play lease and return to the selection."""
        had_lease = False
        if self.pending is not None and self.pending.get("leased"):
            self.pending = None
            had_lease = True
        if self.current_entry is not None and self.current_entry.get("leased"):
            self.switch_to = "release"
            self._recovering_error = False
            self._wake.set()
            had_lease = True
        elif had_lease:
            self.switch_to = "reload" if self._reload else None
        return had_lease

    def request_reload(self):
        self._reload = True

    def skip_random(self, now=None):
        """BOOT button: in a "random" round, fade to the next random pick now. Ignored while a switch, lease or
        maintenance is under way, or when the selection is not random. Returns True if it skipped."""
        now = ticks_ms() if now is None else now
        e = self.current_entry
        if (self.selection != scenes.RANDOM_SCENE or e is None or not e.get("random")
                or self._fading_out or self._starting is not None or self.switch_to is not None
                or self.pending is not None or self.maintenance is not None):
            return False
        if self._skip_t is not None and ticks_diff(now, self._skip_t) < BUTTON_GAP_MS:
            return False
        self._skip_t = now
        self.switch_to = scenes.RANDOM_SCENE  # play() fades out, _next_entry() picks another pool scene
        self._wake.set()
        return True

    def request_maintenance(self, job):
        """Run `await job()` between scenes (OTA): the scene fades out and is unloaded, LEDs stay blank."""
        if self.maintenance is not None:
            raise ValueError("busy")
        self.maintenance = job
        self._wake.set()

    async def _maintain(self):
        job = self.maintenance
        self.out.level = 0.0
        self.out.blank()
        self.diag.clear_scene()  # no scene runs now: a restart during the update check names none
        gc.collect()
        try:
            await job()
        except Exception as e:
            print("[coord] maintenance failed:")
            print_exc(e)
        finally:
            self.maintenance = None
            gc.collect()

    def request_scene(self, name, for_s=None, params=None):
        """Play `name`. With `for_s`: a lease, after which the selection resumes
        (repeating while it plays extends the lease). Without `for_s`: updates the
        in-RAM selection and plays it forever. Returns None, or an error string."""
        reg = scenes.SCENES.get(name)
        if reg is None:
            self._record_error(name, "unknown scene")
            self._recovering_error = False
            return "unknown scene"
        if not scenes.supports_orientation(name, self._orient[2]):
            return "scene requires %s orientation" % ("portrait" if self._orient[2] else "landscape")
        self.failed_until.pop(name, None)
        self._recovering_error = False
        merged_params = dict(self.scene_params.get(name) or {})
        if params:
            merged_params.update(params)
        if for_s is not None:
            if (self.current == name and not params
                    and not self._fading_out and self.switch_to is None):
                if self.current_entry is not None and self.current_entry.get("leased"):
                    want = ticks_diff(ticks_ms(), self._t0) + int(float(for_s) * 1000)
                    if self._dur is None or want > self._dur:
                        self._dur = want
                return None
            entry = make_entry(name, for_s, merged_params or None)
            entry["leased"] = True
            self.pending = entry
            self.switch_to = name
            self._wake.set()
            return None
        self.selection = name
        if (self.current == name and not params
                and not self._fading_out and not self._reload):
            if self.current_entry is not None:
                self.current_entry["leased"] = False
                self.current_entry["for_s"] = None
            self._dur = None
            self.pending = None
            self.switch_to = None
            self.scene_error = None
            return None
        self.pending = make_entry(name, None, merged_params) if params else None
        self.switch_to = name
        self._wake.set()
        return None

    def set_dim(self, level, fade_ms=800, for_s=None, mode=None):
        """Replace-mode master dim: level None clears manual dim and lease (back to base dim);
        with for_s a lease, else manual dim. Returns None, or an error string."""
        if mode is not None and mode != "replace":
            return "unknown dim mode"
        if level is None:
            self.manual_dim = None
            self._dim_lease = None
        elif for_s:
            self._dim_lease = (level, ticks_add(ticks_ms(), int(float(for_s) * 1000)))
        else:
            self.manual_dim = level
            self._dim_lease = None
        self._set_dim_target(self._wanted_dim(), fade_ms)
        return None

    def _find_overlay(self, name):
        for o in self.out.overlays:
            if getattr(o, "name", None) == name:
                return o
        return None

    def _show_overlay(self, name, show):
        """Set an overlay's visibility, creating clock / marquee (with base config settings)
        when it must show and is missing. Hiding one that does not exist is fine.
        False = this overlay cannot exist on this panel."""
        ov = self._find_overlay(name)
        if ov is None and name not in ("clock", "marquee"):
            return False
        if ov is None and show:
            if name == "clock":
                import ov_clock
                if not ov_clock.supported(self.cfg):
                    return False
                ov = self._new_clock(self._clock_options())
            else:
                import ov_marquee
                if not ov_marquee.supported(self.cfg):
                    return False
                ov = self._new_marquee(self._ov_options("marquee"))
            self.out.overlays.append(ov)
        if ov is not None:
            ov.visible = bool(show)
        return True

    def _restore_overlay(self, name):
        """Back to what the config says: present and visible, or absent."""
        want = self._overlay_conf().get(name)
        ov = self._find_overlay(name)
        while ov is not None:      # rebuilt from the config: also drops settings a lease's cfg set
            self.out.overlays.remove(ov)
            ov = self._find_overlay(name)
        if name == "clock":
            if want is not None and want is not False:
                import ov_clock
                if ov_clock.supported(self.cfg):
                    self.out.overlays.append(self._new_clock(self._clock_options()))
        elif name == "marquee":
            if want is not None and want is not False:
                import ov_marquee
                if ov_marquee.supported(self.cfg):
                    self.out.overlays.append(self._new_marquee(self._ov_options("marquee")))
            else:
                self._ensure_marquee_link(False)

    def _expire_leases(self, now):
        """PC leases (dim, overlays) that ran out go back to the config."""
        if self._dim_lease is not None and ticks_diff(now, self._dim_lease[1]) >= 0:
            self._dim_lease = None
            self._set_dim_target(self._wanted_dim(), self.fade_ms)
        for name in list(self._ov_leases):
            if ticks_diff(now, self._ov_leases[name][1]) >= 0:
                del self._ov_leases[name]
                self._restore_overlay(name)
        if self._orient_preview is not None and ticks_diff(now, self._orient_preview[3]) >= 0:
            self._orient_preview = None
            self._set_orient_overlay(False)
            self._apply_orientation(self._cfg_orient[0], self._cfg_orient[1], self._cfg_orient[2], restart=True)

    def set_overlay(self, name, show=None, cfg=None, for_s=None):
        """PC overlay command. show with for_s = a lease on top of the config
        (renewing it extends it); show without for_s = until the next config reload.
        cfg (clock / marquee) re-creates the overlay with new settings, keeping its visibility.
        Returns False when the overlay is not available on this panel."""
        ov = self._find_overlay(name)
        if cfg is not None:
            if name not in ("clock", "marquee"):
                return False
            if name == "clock":
                import ov_clock
                if not ov_clock.supported(self.cfg):
                    return False
                new = self._new_clock(cfg if isinstance(cfg, dict) else {}, from_config=False)
            else:
                import ov_marquee
                if not ov_marquee.supported(self.cfg):
                    return False
                new = self._new_marquee(cfg if isinstance(cfg, dict) else {}, from_config=False)
            if ov is not None:
                new.visible = ov.visible
                self.out.overlays.remove(ov)
            elif show is None:
                new.visible = True
            self.out.overlays.append(new)
            ov = new
        if show is None:
            if ov is None:
                return False
            if not for_s:
                return True
            show = ov.visible      # cfg with for_s: a lease (the settings go back on expiry)
        if not self._show_overlay(name, show):
            return False
        if for_s:
            self._ov_leases[name] = (bool(show), ticks_add(ticks_ms(), int(float(for_s) * 1000)))
        else:
            self._ov_leases.pop(name, None)
        return True


def _unit(v):
    """v is a number in 0..1 (not a bool)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0.0 <= v <= 1.0


def main(config=None):
    coord = Coordinator(config)  # lights the status LED (boot)
    stopped = False
    try:
        asyncio.run(coord.run())
    except KeyboardInterrupt:
        stopped = True
        print("\n[coord] stopped")
    except BaseException as e:  # noqa: B036 -- slotboot resets the board next: tell the next boot why
        try:
            coord.diag.mark_crash(e)
        except Exception:  # noqa: S110 -- e.g. MemoryError with the heap exhausted: never mask the crash itself
            pass
        raise
    finally:
        coord.out.blank()
        if hasattr(coord.np, "close"):
            coord.np.close()
        if stopped:
            coord.led.repl()  # steady dim white: stopped at the REPL (Ctrl-C, mpremote, USB setup)
        else:
            coord.led.off()  # dark LED = coordinator not running (crash; slotboot resets or shows red)
