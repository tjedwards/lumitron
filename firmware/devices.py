"""
Lumitron -- Hardware Device Registry & Panel Profile Configuration

Built-in panel profiles. Each board says which profile it drives in its own
`device.json` on flash (written at provisioning, never part of the repo or an
update bundle), e.g.:

    {"name": "panel-01", "profile": "21x31"}

Optional keys: "pin", "notes", "status_led" ({"pin": 21, "order": "rgb"}, or
null for no LED) and "power" (merged over profile-level power settings).
Provisioning keys (written by `lumitron setup` / tools/provision.py over USB):
"wifi" ({"ssid": ..., "password": ...}), "tz" ({"offset_hours": -6, "us_dst": true})
and "control_token" (the LAN token). local_settings() reads them, with a one-time
fallback to the legacy local_secrets.py.

The factory chip ID (machine.unique_id()) is still reported as `device_id`:
    import binascii, machine
    print(binascii.hexlify(machine.unique_id()).decode())
"""

import json

import binascii
import os
import random
import time

try:
    import machine
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False


def seed_rng():
    s = 0
    try:
        s = int.from_bytes(os.urandom(4), "big")
    except Exception:
        pass
    s ^= time.ticks_us() if hasattr(time, "ticks_us") else (int(time.time() * 1000000) & 0xFFFFFFFF)
    random.seed(s)
    return s


# =============================================================================
# Panel Geometry & Wiring Profiles
# =============================================================================
# Coordinates use x = 0..cols-1 (left to right) and y = 0..rows-1 (bottom to top).
PANEL_PROFILES = {
    "11x16": {
        "cols": 11, "rows": 16, "leds_per_col": 16, "sacrificial_row": None,
        "origin": "bottom_left", "topology": "serpentine", "pin": 1,
    },
    "21x31": {
        "cols": 21, "rows": 31, "leds_per_col": 32, "sacrificial_row": "top",
        "origin": "bottom_right", "topology": "interleaved_column", "pin": 1,
    },
    "21x32": {
        "cols": 21, "rows": 32, "leds_per_col": 33, "sacrificial_row": "top",
        "origin": "bottom_right", "topology": "interleaved_column", "pin": 1,
    },
}


# =============================================================================
# Per-device settings
# =============================================================================
# Per-board data lives in DEVICE_JSON on the board's flash. DEVICES is an optional
# built-in fallback keyed by lowercase hex machine.unique_id(); keep it empty in
# the repo so no chip IDs are published. Entry shape (same keys as device.json):
#     "<12-hex chip id>": {"name": "panel-02", "profile": "21x32"},
DEVICE_JSON = "/device.json"   # absolute: the app may later run from an OTA slot directory
DEVICE_KEYS = ("name", "profile", "pin", "notes", "status_led", "power",
               "channel", "auto_update", "feed_url", "dev_feed",  # OTA keys: protocol/OTA.md section 7
               "wifi", "tz", "control_token",                    # provisioning (lumitron setup)
               "networks")                                        # more known Wi-Fi (provision.py --networks)
SECRET_KEYS = ("wifi", "control_token", "networks")  # never printed, not even when invalid
MAX_NETWORKS = 8
TOKEN_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
DEVICES = {}

DEFAULT_PROFILE = "21x31"


def _valid_device_value(key, v):
    if key in ("name", "notes"):
        return isinstance(v, str) and (key == "notes" or v != "")
    if key == "profile":
        return isinstance(v, str) and v in PANEL_PROFILES
    if key == "pin":
        return isinstance(v, int) and not isinstance(v, bool) and v >= 0
    if key in ("status_led", "power"):
        return isinstance(v, dict) or (key == "status_led" and v is None)
    if key == "channel":
        return v in ("stable", "beta")
    if key == "auto_update":
        return v in ("auto", "notify", "off")
    if key == "feed_url":
        return isinstance(v, str) and (v.startswith("https://") or v.startswith("http://")) and len(v) <= 200
    if key == "dev_feed":
        return isinstance(v, bool)
    if key == "wifi":
        return valid_wifi(v)
    if key == "networks":
        return valid_networks(v)
    if key == "tz":
        return valid_tz(v)
    if key == "control_token":
        return valid_token(v)
    return False


def valid_wifi(v):
    if not isinstance(v, dict) or not isinstance(v.get("ssid"), str):
        return False
    pw = v.get("password", "")
    if not isinstance(pw, str):
        return False
    n, m = len(v["ssid"].encode()), len(pw.encode())
    return 1 <= n <= 32 and (m == 0 or 8 <= m <= 64)


def valid_networks(v):
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_NETWORKS:
        return False
    for w in v:
        if not valid_wifi(w):
            return False
    return True


def known_networks(d):
    out, seen = [], set()
    for w in ([d["wifi"]] if d.get("wifi") else []) + list(d.get("networks") or ()):
        if w["ssid"] not in seen:
            seen.add(w["ssid"])
            out.append((w["ssid"], w.get("password", "")))
    return out


def valid_tz(v):
    if not isinstance(v, dict) or not isinstance(v.get("us_dst"), bool):
        return False
    h = v.get("offset_hours")
    return isinstance(h, (int, float)) and not isinstance(h, bool) and -12 <= h <= 14 and h * 4 == int(h * 4)


def valid_token(v):
    if not isinstance(v, str) or not 16 <= len(v) <= 64:
        return False
    for c in v:
        if c not in TOKEN_CHARS:
            return False
    return True


def sanitize_device_entry(data, source=DEVICE_JSON):
    if not isinstance(data, dict):
        print("[devices] ignoring %s: not an object" % source)
        return None
    out = {}
    for k in DEVICE_KEYS:
        if k in data:
            v = data[k]
            if _valid_device_value(k, v):
                out[k] = v
            else:
                print("[devices] ignoring bad %r in %s%s" % (k, source, "" if k in SECRET_KEYS else ": %r" % (v,)))
    return out


def local_settings(path=None):
    d = (load_device_json(path) if (path or IS_MICROPYTHON) else None) or {}
    try:
        import local_secrets as ls
    except ImportError:
        ls = None
    g = getattr
    nets = known_networks(d)
    if not nets and g(ls, "WIFI_SSID", ""):
        nets = [(ls.WIFI_SSID, g(ls, "WIFI_PASS", ""))]
    tz, tok = d.get("tz"), d.get("control_token")
    return {
        "wifi_ssid": nets[0][0] if nets else "",
        "wifi_pass": nets[0][1] if nets else "",
        "networks": nets,
        "tz_hours": tz["offset_hours"] if tz else g(ls, "TIMEZONE_OFFSET_HOURS", -6),
        "us_dst": tz["us_dst"] if tz else g(ls, "USE_US_DST", True),
        "token": tok or g(ls, "CONTROL_TOKEN", ""),
        "ntp_host": g(ls, "NTP_HOST", "pool.ntp.org"),
    }


def load_device_json(path=None):
    path = path or DEVICE_JSON
    try:
        with open(path) as f:
            data = json.load(f)
    except OSError:
        return None
    except Exception as e:
        print("[devices] unreadable %s: %r" % (path, e))
        return None
    return sanitize_device_entry(data, path)


def get_device_id():
    return binascii.hexlify(machine.unique_id()).decode() if IS_MICROPYTHON else None


def get_device_config(profile_override=None):
    dev = get_device_id()
    ent = load_device_json() if IS_MICROPYTHON else None
    if ent is None and dev and dev in DEVICES:
        ent = sanitize_device_entry(DEVICES[dev], "DEVICES")

    if profile_override:
        prof = profile_override
    elif ent and ent.get("profile"):
        prof = ent["profile"]
    elif not IS_MICROPYTHON:
        prof = os.environ.get("LUMITRON_PROFILE", DEFAULT_PROFILE)
    else:
        print("[devices] no profile in %s for %s; using %s" % (DEVICE_JSON, dev, DEFAULT_PROFILE))
        prof = DEFAULT_PROFILE

    if prof not in PANEL_PROFILES:
        raise ValueError("unknown profile: %s" % prof)

    cfg = dict(PANEL_PROFILES[prof])
    if ent:
        for k in ("name", "pin", "notes", "status_led"):
            if k in ent:
                cfg[k] = ent[k]
        if "power" in ent:
            pw = dict(cfg.get("power") or {})
            pw.update(ent["power"])
            cfg["power"] = pw
    cfg.setdefault("name", ("lumitron-" + dev) if dev else ("desktop-" + prof))
    cfg["profile"] = prof
    cfg["device_id"] = dev
    cfg["phys_cols"] = cfg["cols"]
    cfg["phys_rows"] = cfg["rows"]
    cfg["num_leds"] = cfg["cols"] * cfg["leds_per_col"]
    seed_rng()
    return cfg


def effective_dims(cfg, landscape=False):
    """Logical (cols, rows) for the given orientation (swapped in landscape)."""
    pc = cfg.get("phys_cols", cfg["cols"])
    pr = cfg.get("phys_rows", cfg["rows"])
    return (pr, pc) if landscape else (pc, pr)


def get_pixel_index(x, y, cfg):
    top, lpc = cfg["topology"], cfg["leds_per_col"]
    pc = cfg.get("phys_cols", cfg["cols"])
    pr = cfg.get("phys_rows", cfg["rows"])
    if top == "serpentine":
        return x * lpc + (y if x % 2 == 0 else pr - 1 - y)
    if top == "interleaved_column":
        o = cfg["origin"]
        if o not in ("bottom_left", "bottom_right", "top_left", "top_right"):
            raise ValueError("bad origin: %s" % o)
        col = (pc - 1 - x) if o.endswith("_right") else x
        ya = (pr - 1 - y) if o.startswith("top_") else y
        cb = col * lpc
        return cb + (ya // 2) if ya % 2 == 0 else cb + lpc - 1 - (ya // 2)
    raise ValueError("bad topology: %s/%s" % (top, cfg["origin"]))


def build_index_table(cfg, invert_x=False, invert_y=False, landscape=False):
    pc = cfg.get("phys_cols", cfg["cols"])
    pr = cfg.get("phys_rows", cfg["rows"])
    cols, rows = (pr, pc) if landscape else (pc, pr)
    out = []
    for y in range(rows):
        ly = (rows - 1 - y) if invert_y else y
        for x in range(cols):
            lx = (cols - 1 - x) if invert_x else x
            if landscape:
                out.append(get_pixel_index(pc - 1 - ly, lx, cfg))
            else:
                out.append(get_pixel_index(lx, ly, cfg))
    return tuple(out)
