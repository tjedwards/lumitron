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
    """
    Seed Python's PRNG using hardware entropy (ESP32-S3 TRNG via os.urandom)
    mixed with microsecond uptime so cold boots never repeat the same sequence.
    """
    seed_val = 0
    try:
        seed_val = int.from_bytes(os.urandom(4), "big")
    except Exception:
        pass
    if hasattr(time, "ticks_us"):
        seed_val ^= time.ticks_us()
    else:
        seed_val ^= int(time.time() * 1000000) & 0xFFFFFFFF
    random.seed(seed_val)
    return seed_val


# =============================================================================
# Panel Geometry & Wiring Profiles
# =============================================================================
# Coordinates use x = 0..cols-1 (left to right) and y = 0..rows-1 (bottom to top).
PANEL_PROFILES = {
    "11x16": {
        "cols": 11,
        "rows": 16,
        "leds_per_col": 16,
        "sacrificial_row": None,
        "origin": "bottom_left",
        "topology": "serpentine",
        "pin": 1,
    },
    "21x31": {
        "cols": 21,
        "rows": 31,            # 32 rows total including sacrificial row along top
        "leds_per_col": 32,    # 16 up + 1 sacrificial (offset 16) + 15 down
        "sacrificial_row": "top",
        "origin": "bottom_right",
        "topology": "interleaved_column",
        "pin": 1,
    },
    "21x32": {
        "cols": 21,
        "rows": 32,            # 33 rows total including sacrificial row along top
        "leds_per_col": 33,    # 16 up + 1 sacrificial (offset 16) + 16 down
        "sacrificial_row": "top",
        "origin": "bottom_right",
        "topology": "interleaved_column",
        "pin": 1,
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
    if key == "status_led":
        return v is None or isinstance(v, dict)
    if key == "power":
        return isinstance(v, dict)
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


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def valid_wifi(v):
    """{"ssid": 1..32 bytes, "password": "" (open network) or 8..64 chars (WPA2 passphrase / 64 hex)}."""
    if not isinstance(v, dict) or not isinstance(v.get("ssid"), str):
        return False
    pw = v.get("password", "")
    if not isinstance(pw, str):
        return False
    n, m = len(v["ssid"].encode()), len(pw.encode())
    return 1 <= n <= 32 and (m == 0 or 8 <= m <= 64)


def valid_networks(v):
    """A list of 1..MAX_NETWORKS valid_wifi entries (the board joins whichever is in range)."""
    return isinstance(v, list) and 1 <= len(v) <= MAX_NETWORKS and all(valid_wifi(w) for w in v)


def known_networks(d):
    """[(ssid, password)] from a device.json dict: "wifi" first (what Set up panel wrote), then "networks",
    without repeating an SSID."""
    out = []
    seen = set()
    for w in ([d["wifi"]] if d.get("wifi") else []) + list(d.get("networks") or ()):
        if w["ssid"] not in seen:
            seen.add(w["ssid"])
            out.append((w["ssid"], w.get("password", "")))
    return out


def valid_tz(v):
    """{"offset_hours": -12..14 in quarter hours, "us_dst": bool}."""
    if not isinstance(v, dict) or not _num(v.get("offset_hours")) or not isinstance(v.get("us_dst"), bool):
        return False
    h = v["offset_hours"]
    return -12 <= h <= 14 and h * 4 == int(h * 4)


def valid_token(v):
    return isinstance(v, str) and 16 <= len(v) <= 64 and all(c in TOKEN_CHARS for c in v)


def sanitize_device_entry(data, source=DEVICE_JSON):
    """Keep only well-formed panel keys; a bad value is dropped (and logged), never fatal."""
    if not isinstance(data, dict):
        print("[devices] ignoring %s: not a JSON object" % source)
        return None
    out = {}
    for k in DEVICE_KEYS:
        if k in data:
            if _valid_device_value(k, data[k]):
                out[k] = data[k]
            elif k in SECRET_KEYS:
                print("[devices] ignoring bad %r in %s" % (k, source))
            else:
                print("[devices] ignoring bad %r in %s: %r" % (k, source, data[k]))
    return out


def local_settings(path=None):
    """Wi-Fi, timezone and LAN token for this board.

    device.json (provisioned by `lumitron setup`) wins per key; a key it doesn't have falls
    back once to the legacy local_secrets.py, then to the default. Desktop Python reads no
    device.json unless a path is given. Never raises.
    """
    d = (load_device_json(path) if (path or IS_MICROPYTHON) else None) or {}
    try:
        import local_secrets as ls
    except ImportError:
        ls = None
    nets = known_networks(d)
    if not nets and getattr(ls, "WIFI_SSID", ""):
        nets = [(ls.WIFI_SSID, getattr(ls, "WIFI_PASS", ""))]
    tz = d.get("tz")
    tok = d.get("control_token")
    return {
        "wifi_ssid": nets[0][0] if nets else "",
        "wifi_pass": nets[0][1] if nets else "",
        "networks": nets,
        "tz_hours": tz["offset_hours"] if tz else getattr(ls, "TIMEZONE_OFFSET_HOURS", -6),
        "us_dst": tz["us_dst"] if tz else getattr(ls, "USE_US_DST", True),
        "token": tok if tok else getattr(ls, "CONTROL_TOKEN", ""),
        "ntp_host": getattr(ls, "NTP_HOST", "pool.ntp.org"),
    }


def load_device_json(path=None):
    """Return the sanitized panel keys of the board's device.json, or None if absent/unreadable.

    Never raises: a corrupt file (bad JSON, bad UTF-8 -- UnicodeError is not a ValueError on
    MicroPython) must not stop the board from booting with its default profile.
    """
    path = path or DEVICE_JSON
    try:
        with open(path) as f:
            data = json.load(f)
    except OSError:
        return None
    except Exception as e:
        print("[devices] ignoring unreadable %s: %r" % (path, e))
        return None
    return sanitize_device_entry(data, path)


def get_device_id():
    """Return lowercase 12-char hex factory chip ID on MicroPython, or None on desktop."""
    if not IS_MICROPYTHON:
        return None
    return binascii.hexlify(machine.unique_id()).decode()


def get_device_config(profile_override=None):
    """
    Resolve the active panel configuration dict.

    On MicroPython: reads device.json, else looks up machine.unique_id() in
    DEVICES, else DEFAULT_PROFILE.
    On desktop Python: uses profile_override, env var LUMITRON_PROFILE,
    or DEFAULT_PROFILE.
    """
    dev_id = get_device_id()
    dev_entry = load_device_json() if IS_MICROPYTHON else None
    if dev_entry is None and dev_id and dev_id in DEVICES:
        dev_entry = sanitize_device_entry(DEVICES[dev_id], "DEVICES")

    if profile_override:
        profile_name = profile_override
    elif dev_entry and dev_entry.get("profile"):
        profile_name = dev_entry["profile"]
    elif not IS_MICROPYTHON:
        profile_name = os.environ.get("LUMITRON_PROFILE", DEFAULT_PROFILE)
    else:
        print(
            "[devices] No profile in %s for board '%s'; falling back to '%s'."
            % (DEVICE_JSON, dev_id, DEFAULT_PROFILE)
        )
        profile_name = DEFAULT_PROFILE

    if profile_name not in PANEL_PROFILES:
        raise ValueError("Unknown panel profile: %s" % profile_name)

    cfg = dict(PANEL_PROFILES[profile_name])
    if dev_entry:
        for key in ("name", "pin", "notes", "status_led"):  # status_led None = no LED
            if key in dev_entry:
                cfg[key] = dev_entry[key]
        if "power" in dev_entry:
            # Per-device power settings (lumitron_power.py) merged over any profile-level ones
            power = dict(cfg.get("power") or {})
            power.update(dev_entry["power"])
            cfg["power"] = power
    cfg.setdefault("name", "desktop-" + profile_name if not dev_id else "lumitron-" + dev_id)
    cfg["profile"] = profile_name
    cfg["device_id"] = dev_id
    cfg["num_leds"] = cfg["cols"] * cfg["leds_per_col"]
    seed_rng()
    return cfg


def get_pixel_index(x, y, cfg):
    """
    Map logical coordinates (x: 0..cols-1 left->right, y: 0..rows-1 bottom->top)
    to the physical LED index along the WS2812 data chain.
    """
    topology = cfg["topology"]
    leds_per_col = cfg["leds_per_col"]
    base = x * leds_per_col

    if topology == "serpentine":
        if x % 2 == 0:
            return base + y
        return base + (cfg["rows"] - 1 - y)

    if topology == "interleaved_column":
        origin = cfg["origin"]
        if origin not in ("bottom_left", "bottom_right", "top_left", "top_right"):
            raise ValueError("Unsupported panel origin: %s" % origin)
        col = (cfg["cols"] - 1 - x) if origin.endswith("_right") else x
        y_along = (cfg["rows"] - 1 - y) if origin.startswith("top_") else y
        col_base = col * leds_per_col
        # Forward pass on even y_along (0, 2, ...), sacrificial at far end, return pass on odd y_along
        if y_along % 2 == 0:
            return col_base + (y_along // 2)
        return col_base + (leds_per_col - 1) - (y_along // 2)

    raise ValueError("Unsupported panel topology/origin: %s / %s" % (topology, cfg["origin"]))


def build_index_table(cfg, invert_x=False, invert_y=False):
    """
    Precompute a flat tuple of physical LED indices indexed by (y * cols + x)
    for fast per-frame rendering in MicroPython.
    invert_x / invert_y mirror the logical grid before wiring lookup.
    """
    cols = cfg["cols"]
    rows = cfg["rows"]
    return tuple(
        get_pixel_index(
            (cols - 1 - x) if invert_x else x,
            (rows - 1 - y) if invert_y else y,
            cfg,
        )
        for y in range(rows)
        for x in range(cols)
    )
