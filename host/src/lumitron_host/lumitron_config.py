"""lumitron.json as a document: daemon settings, user settings, push compiler, validation, writes.

Only the daemon writes lumitron.json (through ``ConfigStore``); hand edits keep working.
``file_sha`` hashes the *whole* file (the config API's optimistic concurrency);
``LumitronFile.sha`` hashes only the pushed panel body.

The push compiler turns lumitron.json into the panel's config: everything minus ``pc``,
``version`` and ``REMOVED_PANEL_KEYS`` (still present in old files). User settings
(``PUT /lumitron/settings``) are ``brightness``, ``scenes``, ``orientation``, ``status_led``
and ``lock_idle`` (stored as ``pc.lock_idle``); see ``DEFAULT_SETTINGS``. ``status_led.level``
is also pushed as the older ``status_led_level`` key, which firmware from before the status_led object
(2026-12-04, still proto 1) reads.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import CONFIG_DIR
from .discovery import is_broadcast_or_auto
from .lumitron_rules import LOCK_ACTIONS

LUMITRON_CONFIG_PATH = CONFIG_DIR / "lumitron.json"
MAX_CONFIG_BYTES = 16384  # the panel refuses bigger pushes
REMOVED_PANEL_KEYS = ("playlist", "shuffle", "schedule", "brightness_curve", "usb_scene", "dim", "dim_cap")
# Scene / overlay params consumed only by the PC companion (never pushed to the panel, for privacy).
# `feed_url` is pushed so the panel can fetch standalone RSS feeds over Wi-Fi when no PC is attached.
HOST_ONLY_SCENE_PARAMS: dict[str, tuple[str, ...]] = {
    "marquee": ("location",),
}
HOST_ONLY_OVERLAY_PARAMS: dict[str, tuple[str, ...]] = {
    "marquee": ("location",),
}

# Status LED states: solid base (updating / error / ok_pc / ok), pulses (n flashes over base; 0 disables),
# one-shot flashes (cmd / config), and steady REPL (repl). Same states/defaults as firmware/lumitron_led.py.
LED_PULSE_STATES = ("rolled_back", "abi", "wifi", "time", "usb", "boot")
LED_STATES = ("updating", "error", "ok_pc", "ok", *LED_PULSE_STATES, "cmd", "config", "repl")
LED_MAX_N = 9

DEFAULT_SETTINGS: dict[str, Any] = {
    "brightness": {"standard": 1.0, "hdr": 1.0},  # 100 % = each scene's own tuned maximum
    "scenes": {},
    "orientation": {"invert_x": False, "invert_y": False, "landscape": False},
    "status_led": {  # same defaults as firmware/lumitron_led.py (what the panel does without a config)
        "level": 0.1,
        "states": {
            "updating": {"color": [0, 64, 255]},
            "error": {"color": [255, 0, 0]},
            "ok_pc": {"color": [0, 255, 220]},
            "ok": {"color": [0, 255, 0]},
            "rolled_back": {"color": [255, 0, 160], "n": 2},
            "abi": {"color": [150, 0, 255], "n": 3},
            "wifi": {"color": [255, 96, 0], "n": 2},
            "time": {"color": [255, 220, 0], "n": 1},
            "usb": {"color": [255, 150, 0], "n": 3},
            "boot": {"color": [255, 255, 255], "n": 1},
            "cmd": {"color": [255, 255, 255]},
            "config": {"color": [255, 255, 255]},
            "repl": {"color": [255, 255, 255]},
        },
    },
    "lock_idle": {"action": "nothing", "level": 0.2},
}
SETTINGS_KEYS = tuple(DEFAULT_SETTINGS)


class ConfigUnreadable(ValueError):
    """lumitron.json exists but cannot be read or parsed: it is never written over blindly."""


def file_sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _unit(v: Any) -> bool:
    return _num(v) and 0.0 <= float(v) <= 1.0


def _int_in(v: Any, lo: int, hi: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _color(v: Any) -> bool:
    return isinstance(v, list) and len(v) == 3 and all(_int_in(c, 0, 255) for c in v)


def _scene_param_val(v: Any) -> bool:
    return v is None or isinstance(v, (bool, str)) or _num(v) or _color(v)


def _clamp(v: Any, lo: float, hi: float, default: float) -> float:
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return default


def _panel_json(panel: dict[str, Any]) -> bytes:
    return json.dumps(panel, separators=(",", ":")).encode("utf-8")


def _strip_overlay_host_keys(ov_map: Any) -> dict[str, Any] | None:
    if not isinstance(ov_map, dict):
        return None
    changed: dict[str, Any] | None = None
    for ov_name, strip_keys in HOST_ONLY_OVERLAY_PARAMS.items():
        val = ov_map.get(ov_name)
        if isinstance(val, dict) and any(k in val for k in strip_keys):
            if changed is None:
                changed = dict(ov_map)
            # Keep an empty dict ({}) so the overlay stays enabled with defaults on the panel.
            changed[ov_name] = {k: v for k, v in val.items() if k not in strip_keys}
    return changed


def compile_panel_config(obj: dict[str, Any]) -> dict[str, Any]:
    """lumitron.json object -> the panel config to push (see the module docstring)."""
    out = {k: v for k, v in obj.items() if k not in ("pc", "version") and k not in REMOVED_PANEL_KEYS}
    sel = out.get("selection")
    if isinstance(sel, dict):
        stripped_ov = _strip_overlay_host_keys(sel.get("overlays"))
        if stripped_ov is not None:
            out["selection"] = {**sel, "overlays": stripped_ov}
    stripped_top_ov = _strip_overlay_host_keys(out.get("overlays"))
    if stripped_top_ov is not None:
        out["overlays"] = stripped_top_ov
    scenes = out.get("scenes")
    if isinstance(scenes, dict):
        new_scenes: dict[str, Any] | None = None
        for scene_name, entry in scenes.items():
            if not isinstance(entry, dict):
                continue
            new_entry: dict[str, Any] | None = None
            strip_keys = HOST_ONLY_SCENE_PARAMS.get(scene_name)
            params = entry.get("params")
            if strip_keys and isinstance(params, dict) and any(k in params for k in strip_keys):
                new_entry = dict(entry)
                new_params = {k: v for k, v in params.items() if k not in strip_keys}
                if new_params:
                    new_entry["params"] = new_params
                else:
                    new_entry.pop("params", None)
            for ov_name, ov_strip in HOST_ONLY_OVERLAY_PARAMS.items():
                ov_val = (new_entry if new_entry is not None else entry).get(ov_name)
                if isinstance(ov_val, dict) and any(k in ov_val for k in ov_strip):
                    if new_entry is None:
                        new_entry = dict(entry)
                    new_entry[ov_name] = {k: v for k, v in ov_val.items() if k not in ov_strip}
            if new_entry is not None:
                if new_scenes is None:
                    new_scenes = dict(scenes)
                if new_entry:
                    new_scenes[scene_name] = new_entry
                else:
                    new_scenes.pop(scene_name, None)
        if new_scenes is not None:
            if new_scenes:
                out["scenes"] = new_scenes
            else:
                out.pop("scenes", None)
    led = out.get("status_led")
    if isinstance(led, dict) and _unit(led.get("level")):
        out["status_led_level"] = led["level"]  # firmware from before the status_led object
    return out


def panel_body(obj: dict[str, Any]) -> bytes:
    return _panel_json(compile_panel_config(obj))


def _preserve_missing_host_keys(dst: dict[str, Any], kept: dict[str, Any]) -> None:
    """Keep host-only values stripped from the panel unless the phone explicitly set a non-empty value."""
    for k, v in kept.items():
        pv = dst.get(k)
        if not (isinstance(pv, str) and pv.strip()):
            dst[k] = v


def merge_panel_config(host_doc: dict[str, Any], panel_doc: dict[str, Any]) -> dict[str, Any]:
    """Merge a panel-side lumitron.json (pulled via TCP `get_config`) into `host_doc`.

    Panel keys win (so edits made from the phone web remote are adopted), while host-only keys
    (`pc`, `version`, and privacy-stripped `HOST_ONLY_SCENE_PARAMS` like marquee location)
    are preserved from `host_doc` unless the panel carries a non-empty phone edit.
    """
    out = {
        k: copy.deepcopy(v)
        for k, v in panel_doc.items()
        if k not in ("pc", "version") and k not in REMOVED_PANEL_KEYS
    }
    if isinstance(out.get("status_led"), dict):
        out.pop("status_led_level", None)
    for host_key in ("pc", "version"):
        if host_key in host_doc:
            out[host_key] = copy.deepcopy(host_doc[host_key])
    host_sel = host_doc.get("selection")
    host_ovs = host_sel.get("overlays") if isinstance(host_sel, dict) else None
    if isinstance(host_ovs, dict):
        for ov_name, keep_keys in HOST_ONLY_OVERLAY_PARAMS.items():
            h_ov = host_ovs.get(ov_name)
            if not isinstance(h_ov, dict):
                continue
            kept = {k: copy.deepcopy(h_ov[k]) for k in keep_keys if k in h_ov}
            if not kept:
                continue
            out_sel = out.get("selection")
            out_ovs = out_sel.get("overlays") if isinstance(out_sel, dict) else None
            if isinstance(out_ovs, dict) and isinstance(out_ovs.get(ov_name), dict):
                _preserve_missing_host_keys(out_ovs[ov_name], kept)
    host_scenes = host_doc.get("scenes")
    if isinstance(host_scenes, dict):
        for scene_name, keep_keys in HOST_ONLY_SCENE_PARAMS.items():
            h_ent = host_scenes.get(scene_name)
            h_params = h_ent.get("params") if isinstance(h_ent, dict) else None
            if not isinstance(h_params, dict):
                continue
            kept = {k: copy.deepcopy(h_params[k]) for k in keep_keys if k in h_params}
            if not kept:
                continue
            scenes_out = out.setdefault("scenes", {})
            if not isinstance(scenes_out, dict):
                scenes_out = {}
                out["scenes"] = scenes_out
            p_ent = scenes_out.get(scene_name)
            if not isinstance(p_ent, dict):
                p_ent = {}
                scenes_out[scene_name] = p_ent
            p_params = p_ent.get("params")
            if not isinstance(p_params, dict):
                p_params = {}
                p_ent["params"] = p_params
            _preserve_missing_host_keys(p_params, kept)
        for scene_name, h_ent in host_scenes.items():
            if not isinstance(h_ent, dict):
                continue
            for ov_name, keep_keys in HOST_ONLY_OVERLAY_PARAMS.items():
                h_ov = h_ent.get(ov_name)
                if not isinstance(h_ov, dict):
                    continue
                kept = {k: copy.deepcopy(h_ov[k]) for k in keep_keys if k in h_ov}
                if not kept:
                    continue
                out_scenes = out.get("scenes")
                out_ent = out_scenes.get(scene_name) if isinstance(out_scenes, dict) else None
                if isinstance(out_ent, dict) and isinstance(out_ent.get(ov_name), dict):
                    _preserve_missing_host_keys(out_ent[ov_name], kept)
    return out


# --------------------------------------------------------------------------- daemon settings


@dataclass
class PcSettings:
    enabled: bool = True
    host: str = "auto"
    device_id: str | None = None
    token: str = ""
    lease_s: float = 30.0
    dim_fade_ms: int = 1500
    lock_idle: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_SETTINGS["lock_idle"]))
    screen_scene: str | None = "screen"
    still_hold_s: float = 600.0
    sleep_ack_timeout_s: float = 1.0

    @property
    def fixed_host(self) -> str | None:
        h = self.host.strip()
        return None if is_broadcast_or_auto(h) else h

    @classmethod
    def from_dict(cls, raw: Any) -> PcSettings:
        s = cls()
        if not isinstance(raw, dict):
            return s

        def name(key: str, default: str | None) -> str | None:
            if key not in raw:
                return default
            return raw[key] if isinstance(raw[key], str) and raw[key] else None

        s.enabled = bool(raw.get("enabled", s.enabled))
        s.host = str(raw.get("host") or "auto")
        s.device_id = name("device_id", None)
        s.token = str(raw.get("token") or "")
        s.lease_s = _clamp(raw.get("lease_s", s.lease_s), 6.0, 3600.0, s.lease_s)
        s.dim_fade_ms = int(_clamp(raw.get("dim_fade_ms", s.dim_fade_ms), 0, 60000, s.dim_fade_ms))
        li = raw.get("lock_idle")
        if isinstance(li, dict):
            action = li.get("action") if li.get("action") in LOCK_ACTIONS else "nothing"
            s.lock_idle = {"action": action, "level": _clamp(li.get("level", 0.2), 0.0, 1.0, 0.2)}
        s.screen_scene = name("screen_scene", s.screen_scene)
        s.still_hold_s = _clamp(raw.get("still_hold_s", s.still_hold_s), 0.0, 86400.0, s.still_hold_s)
        s.sleep_ack_timeout_s = _clamp(raw.get("sleep_ack_timeout_s", s.sleep_ack_timeout_s), 0.2, 4.0,
                                       s.sleep_ack_timeout_s)
        return s


@dataclass
class LumitronFile:
    """lumitron.json split into the panel's config (bytes to push) and the daemon's settings."""

    pc: PcSettings
    panel_body: bytes | None  # None: nothing to push (no file, or no panel keys)
    sha: str | None           # of panel_body (what the panel got), not of the file
    error: str = ""
    unreadable: bool = False  # True: the file exists but could not be read / parsed
    file_sha: str | None = None  # of the whole file (config API concurrency)
    selection: str | None = None  # selection.scene as configured (the desired scene)
    selection_overlays: dict[str, Any] = field(default_factory=dict)  # selection.overlays
    settings: dict[str, Any] = field(default_factory=lambda: settings_view({}))  # desired settings


def load_lumitron_file(path: Path = LUMITRON_CONFIG_PATH) -> LumitronFile:
    loaded = ConfigStore(path).load()
    obj = loaded["config"]
    if obj is None:
        if loaded["error"]:
            return LumitronFile(PcSettings(), None, None, loaded["error"], unreadable=True, file_sha=loaded["sha"])
        return LumitronFile(PcSettings(), None, None)
    sel = obj.get("selection") if isinstance(obj.get("selection"), dict) else {}
    scene = sel.get("scene")
    overlays = sel.get("overlays") if isinstance(sel.get("overlays"), dict) else obj.get("overlays")
    common = {
        "file_sha": loaded["sha"],
        "selection": scene if isinstance(scene, str) and scene else None,
        "selection_overlays": copy.deepcopy(overlays) if isinstance(overlays, dict) else {},
        "settings": settings_view(obj),
    }
    pc = PcSettings.from_dict(obj.get("pc"))
    panel = compile_panel_config(obj)
    if not panel:
        return LumitronFile(pc, None, None, "", **common)
    body = _panel_json(panel)
    if len(body) > MAX_CONFIG_BYTES:
        return LumitronFile(pc, None, None, f"{path.name} panel config is {len(body)} bytes (max {MAX_CONFIG_BYTES})",
                            **common)
    return LumitronFile(pc, body, file_sha(body), "", **common)


# --------------------------------------------------------------------------- validation

_Rules = dict[str, tuple[Callable[[Any], bool], str]]  # key -> (is the value valid, error message)

_UNIT_MSG = "must be a number 0..1"
_LOCK_IDLE_MSG = 'must be {"action": nothing|dim|blank, "level": 0..1}'


def _err(where: str, error: str) -> dict[str, Any]:
    return {"where": where, "error": error}


def _at(where: str, key: str) -> str:
    return f"{where}.{key}" if where else key


def _unknown(obj: dict[str, Any], known: tuple[str, ...], where: str) -> list[dict[str, Any]]:
    return [_err(_at(where, k), "unknown setting") for k in obj if k not in known]


def _check(obj: dict[str, Any], rules: _Rules, where: str = "") -> list[dict[str, Any]]:
    """Errors for the keys of ``obj`` that are present and break their rule."""
    return [_err(_at(where, k), msg) for k, (ok, msg) in rules.items() if k in obj and not ok(obj[k])]


def _section(errs: list[dict[str, Any]], parent: dict[str, Any], key: str, where: str, msg: str) -> dict[str, Any] | None:
    """parent[key] if it is an object; None if absent / null (an error is recorded for any other type)."""
    v = parent.get(key)
    if v is not None and not isinstance(v, dict):
        errs.append(_err(where, msg))
        return None
    return v


def _check_strict(obj: dict[str, Any], rules: _Rules, where: str, strict: bool) -> list[dict[str, Any]]:
    return _check(obj, rules, where) + (_unknown(obj, tuple(rules), where) if strict else [])


def _lock_idle_errors(li: dict[str, Any], where: str, action_required: bool) -> list[dict[str, Any]]:
    errs: list[dict[str, Any]] = []
    if (action_required or "action" in li) and li.get("action") not in LOCK_ACTIONS:
        errs.append(_err(_at(where, "action"), f"must be one of {', '.join(LOCK_ACTIONS)}"))
    return errs + _check(li, {"level": (_unit, _UNIT_MSG)}, where)


def validate_settings_part(obj: dict[str, Any], strict: bool = False) -> list[dict[str, Any]]:
    """The user settings sections of lumitron.json (or of a settings patch). ``strict`` also
    refuses unknown keys inside a section (the settings API); a whole file lets them pass."""
    errs: list[dict[str, Any]] = []

    def section(where: str, rules: _Rules, msg: str, v: Any = None) -> None:
        v = _section(errs, obj, where, where, msg) if v is None else v
        if v is not None:
            errs.extend(_check_strict(v, rules, where, strict))

    unit = (_unit, _UNIT_MSG)
    section("brightness", {"standard": unit, "hdr": unit}, 'must be {"standard": 0..1, "hdr": 0..1}')
    scenes = _section(errs, obj, "scenes", "scenes", "must be an object of scene name -> {brightness, hdr, clock, marquee, params}")
    override: _Rules = {k: (lambda v: v is None or _unit(v), "must be a number 0..1 or null (global)")
                        for k in ("brightness", "hdr")}
    override["clock"] = (lambda v: v is None or isinstance(v, dict), "must be clock options or null (global)")
    override["marquee"] = (lambda v: v is None or isinstance(v, dict), "must be marquee options or null (global)")
    override["params"] = (lambda v: v is None or isinstance(v, dict), "must be an object of scene params or null")
    for name, v in (scenes or {}).items():
        where = f"scenes.{name}"
        if not name:
            errs.append(_err(where, "must be a scene name"))
        elif v is not None:  # null = no override (a patch: remove it)
            if isinstance(v, dict):
                section(where, override, "", v)
                if isinstance(v.get("clock"), dict):  # replaces the global clock options there
                    errs += validate_clock(v["clock"], f"{where}.clock", strict)
                if isinstance(v.get("marquee"), dict):  # replaces the global marquee options there
                    errs += validate_marquee(v["marquee"], f"{where}.marquee", strict)
                if isinstance(v.get("params"), dict):
                    for pk, pv in v["params"].items():
                        if not isinstance(pk, str) or not pk:
                            errs.append(_err(f"{where}.params", "keys must be non-empty strings"))
                        elif not _scene_param_val(pv):
                            errs.append(_err(f"{where}.params.{pk}", "must be a bool, number, string, [r,g,b] or null"))
            else:
                errs.append(_err(where, 'must be {"brightness": 0..1|null, "hdr": 0..1|null, "clock": {...}|null, "marquee": {...}|null, "params": {...}|null}'))
    section("orientation", {k: (lambda v: isinstance(v, bool), "must be true or false")
                            for k in ("invert_x", "invert_y", "landscape")},
            'must be {"invert_x": bool, "invert_y": bool, "landscape": bool}')
    led = obj.get("status_led")
    if led is not None and not isinstance(led, dict):
        errs.append(_err("status_led", 'must be {"level": 0..1, "states": {...}}'))
    elif led is not None:
        errs += _check(led, {"level": (_unit, _UNIT_MSG)}, "status_led")
        errs += _unknown(led, ("level", "states"), "status_led") if strict else []
        states = led.get("states")
        if "states" in led and not isinstance(states, dict):
            errs.append(_err("status_led.states", "must be an object of state -> {color, n}"))
        for name, v in (states if isinstance(states, dict) else {}).items():
            where = f"status_led.states.{name}"
            if name not in LED_STATES:
                errs.append(_err(where, f"unknown state (one of {', '.join(LED_STATES)})"))
            elif not isinstance(v, dict):
                errs.append(_err(where, 'must be {"color": [r, g, b], "n": count}'))
            else:
                n_ok = (lambda x: name in LED_PULSE_STATES and _int_in(x, 0, LED_MAX_N),
                        f"pulse states only: an integer 0..{LED_MAX_N}")
                errs += _check_strict(v, {"color": (_color, "must be [r, g, b] with 0..255 integers"), "n": n_ok},
                                      where, strict)
    return errs


CLOCK_ENUMS: dict[str, tuple[str, ...]] = {
    "layout": ("row", "stack", "large"),
    "anchor": ("tl", "tr", "bl", "br", "top", "bottom", "center"),
    "sep": ("solid", "blink", "throb"),
    "seconds": ("off", "below", "dot", "bar"),
    "blocking": ("none", "box", "shadow"),
    "format": ("12h", "24h"),
    "behavior": ("always", "periodic"),
}
CLOCK_COLORS = ("hours", "minutes", "seconds", "sep")
# box_pct (how much of the scene shows through) is the legacy form of opacity (= 100 - box_pct)
CLOCK_KEYS = (*CLOCK_ENUMS, "offset", "offsets", "colors", "opacity", "box_pct", "period_s", "show_s", "brightness")
CLOCK_MAX_BRIGHTNESS = 0.98
CLOCK_OFFSET_MAX = 64  # matches firmware/ov_clock.py (-64..64); QML UI nudge stays -10..10


def _validate_offsets(offsets: Any, where: str, max_keys: int, max_key_len: int) -> list[dict[str, Any]]:
    if not isinstance(offsets, dict):
        return [_err(where, "must be an object")]
    if len(offsets) > max_keys:
        return [_err(where, f"must have at most {max_keys} mode offsets")]
    errs: list[dict[str, Any]] = []
    for k, v in offsets.items():
        if not isinstance(k, str) or not k or len(k) > max_key_len:
            errs.append(_err(where, f"keys must be non-empty strings <= {max_key_len} chars"))
        elif not (isinstance(v, list) and len(v) == 2
                  and all(_int_in(x, -CLOCK_OFFSET_MAX, CLOCK_OFFSET_MAX) for x in v)):
            errs.append(_err(_at(where, k),
                             f"must be [dx, dy], integers {-CLOCK_OFFSET_MAX}..{CLOCK_OFFSET_MAX}"))
    return errs


def validate_clock(clock: Any, where: str = "clock", strict: bool = False) -> list[dict[str, Any]]:
    """The clock overlay options. ``strict`` (the PUT API) refuses unknown keys; a whole file
    lets them pass, as the panel ignores them."""
    if not isinstance(clock, dict):
        return [_err(where, "must be an object")]
    positive = (lambda v: _num(v) and v > 0, "must be a number > 0")
    errs = _unknown(clock, CLOCK_KEYS, where) if strict else []
    errs += _check(clock, {
        **{k: ((lambda v, a=allowed: v in a), f"must be one of {', '.join(allowed)}")
           for k, allowed in CLOCK_ENUMS.items()},
        "offset": (lambda v: isinstance(v, list) and len(v) == 2 and all(_int_in(x, -CLOCK_OFFSET_MAX, CLOCK_OFFSET_MAX)
                                                                         for x in v),
                   f"must be [dx, dy], integers {-CLOCK_OFFSET_MAX}..{CLOCK_OFFSET_MAX}"),
    }, where)
    if "offsets" in clock:
        errs += _validate_offsets(clock["offsets"], f"{where}.offsets", 32, 32)
    if "colors" in clock:
        cols = clock["colors"]
        if not isinstance(cols, dict):
            errs.append(_err(f"{where}.colors", "must be an object"))
        else:
            errs += _unknown(cols, CLOCK_COLORS, f"{where}.colors") if strict else []
            errs += _check(cols, {k: (_color, "must be [r, g, b], 0..255") for k in CLOCK_COLORS}, f"{where}.colors")
    pct = (lambda v: _num(v) and 0 <= v <= 100, "must be a number 0..100")
    return errs + _check(clock, {
        "opacity": pct,
        "box_pct": pct,
        "period_s": positive,
        "show_s": positive,
        "brightness": (lambda v: _num(v) and 0 <= v <= CLOCK_MAX_BRIGHTNESS,
                       f"must be a number 0..{CLOCK_MAX_BRIGHTNESS}"),
    }, where)


def _patch_keys(cur: Any, patch: dict[str, Any], conv: Callable[[Any], Any] = copy.deepcopy) -> dict[str, Any]:
    """``cur`` (a dict or nothing) with ``patch`` applied: null drops a key, anything else is set."""
    out = cur if isinstance(cur, dict) else {}
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = conv(v)
    return out


def _set_or_drop(obj: dict[str, Any], key: str, value: dict[str, Any]) -> None:
    if value:
        obj[key] = value
    else:
        obj.pop(key, None)


def apply_clock_patch(current: dict[str, Any], patch: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Merge a partial clock patch into the stored clock options: ``colors`` merges per key, every
    other key is replaced, ``null`` drops a key (back to the panel's default). Returns (new, errors);
    the inputs are not modified. ``opacity`` is the one stored form: a legacy ``box_pct`` in a
    patch is stored as ``opacity = 100 - box_pct``, and either key drops a stored ``box_pct``."""
    if not isinstance(patch, dict) or not patch:
        return current, [_err("", "send a JSON object with at least one clock option")]
    bp = patch.get("box_pct")
    if ("box_pct" in patch or "opacity" in patch) and (bp is None or (_num(bp) and 0 <= bp <= 100)):
        patch = {**patch, "box_pct": None}  # (a bad box_pct stays, so validation names it)
        if "opacity" not in patch:  # box_pct null resets opacity too
            patch["opacity"] = None if bp is None else 100 - bp
    keep = {k: v for k, v in patch.items() if v is not None}  # nulls drop keys: validate the rest
    if isinstance(keep.get("colors"), dict):
        keep["colors"] = {c: v for c, v in keep["colors"].items() if v is not None}
    if isinstance(keep.get("offsets"), dict):
        keep["offsets"] = {mk: v for mk, v in keep["offsets"].items() if v is not None}
    errs = validate_clock(keep, "clock", strict=True)
    if errs:
        return current, errs
    new = copy.deepcopy(current)
    colors = patch.get("colors")
    offsets = patch.get("offsets")
    _patch_keys(new, {k: v for k, v in patch.items() if not (k in ("colors", "offsets") and isinstance(v, dict))})
    if isinstance(colors, dict):
        _set_or_drop(new, "colors", _patch_keys(new.get("colors"), colors, list))
    if isinstance(offsets, dict):
        _set_or_drop(new, "offsets", _patch_keys(new.get("offsets"), offsets, list))
    return new, validate_clock(new, "clock")


MARQUEE_ENUMS: dict[str, tuple[str, ...]] = {
    "units": ("auto", "f", "c"),
    "style": ("ticker", "cards", "departure", "stacked", "drum", "wave", "diagonal"),
    "anchor": ("top", "middle", "bottom"),
    "align": ("left", "center", "right"),
    "orientation": ("upright", "left", "right"),
    "font": ("auto", "tiny", "classic", "bold", "tall", "big"),
    "theme": ("amber", "broadway", "neon", "matrix", "ice", "sunset", "rainbow", "vaporwave", "custom"),
    "blocking": ("none", "box", "shadow"),
    "behavior": ("always", "periodic"),
}
MARQUEE_TEXT_MAX: dict[str, int] = {
    "message": 200,
    "location": 40,
    "feed_url": 400,
    "news": 32,
}
MARQUEE_BOOLS = ("show_time", "clock_24h", "weather", "smooth", "card_pan")
MARQUEE_KEYS = (
    *MARQUEE_ENUMS, *MARQUEE_TEXT_MAX, *MARQUEE_BOOLS,
    "offset", "offsets", "wave_amp", "diag_angle", "drum_mag", "card_step",
    "color", "opacity", "brightness", "speed", "hold", "period_s", "show_s", "fade_ms",
)


def validate_marquee(marquee: Any, where: str = "marquee", strict: bool = False) -> list[dict[str, Any]]:
    """The marquee overlay options. ``strict`` (the PUT API) refuses unknown keys."""
    if not isinstance(marquee, dict):
        return [_err(where, "must be an object")]
    errs = _unknown(marquee, MARQUEE_KEYS, where) if strict else []
    errs += _check(marquee, {
        **{k: ((lambda v, a=allowed: v in a), f"must be one of {', '.join(allowed)}")
           for k, allowed in MARQUEE_ENUMS.items()},
        **{k: ((lambda v, m=mx: isinstance(v, str) and len(v) <= m), f"must be a string of at most {mx} characters")
           for k, mx in MARQUEE_TEXT_MAX.items()},
        **{k: (lambda v: isinstance(v, bool), "must be true or false") for k in MARQUEE_BOOLS},
        "offset": (lambda v: isinstance(v, list) and len(v) == 2 and all(_int_in(x, -CLOCK_OFFSET_MAX, CLOCK_OFFSET_MAX)
                                                                         for x in v),
                   f"must be [dx, dy], integers {-CLOCK_OFFSET_MAX}..{CLOCK_OFFSET_MAX}"),
        "wave_amp": (lambda v: _num(v) and 1 <= v <= 5, "must be a number 1..5"),
        "diag_angle": (lambda v: _num(v) and -45 <= v <= 45, "must be a number -45..45"),
        "drum_mag": (lambda v: _num(v) and 1.0 <= v <= 3.5, "must be a number 1.0..3.5"),
        "card_step": (lambda v: _num(v) and 25 <= v <= 100, "must be a number 25..100"),
        "color": (_color, "must be [r, g, b], 0..255"),
        "opacity": (lambda v: _num(v) and 0 <= v <= 100, "must be a number 0..100"),
        "brightness": (lambda v: _num(v) and 0 <= v <= CLOCK_MAX_BRIGHTNESS,
                       f"must be a number 0..{CLOCK_MAX_BRIGHTNESS}"),
        "speed": (lambda v: _num(v) and 0.25 <= v <= 3.0, "must be a number 0.25..3.0"),
        "hold": (lambda v: _num(v) and 0.0 <= v <= 10.0, "must be a number 0..10"),
        "period_s": (lambda v: _num(v) and 1 <= v <= 86400, "must be a number 1..86400"),
        "show_s": (lambda v: _num(v) and 0 <= v <= 86400, "must be a number 0..86400"),
        "fade_ms": (lambda v: _num(v) and 1 <= v <= 60000, "must be a number 1..60000"),
    }, where)
    if "offsets" in marquee:
        errs += _validate_offsets(marquee["offsets"], f"{where}.offsets", 48, 48)
    return errs


def apply_marquee_patch(current: dict[str, Any], patch: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Merge a partial marquee patch into stored marquee overlay options; ``offsets`` merges per key,
    ``null`` drops a key."""
    if not isinstance(patch, dict) or not patch:
        return current, [_err("", "send a JSON object with at least one marquee option")]
    keep = {k: v for k, v in patch.items() if v is not None}
    if isinstance(keep.get("offsets"), dict):
        keep["offsets"] = {mk: v for mk, v in keep["offsets"].items() if v is not None}
    errs = validate_marquee(keep, "marquee", strict=True)
    if errs:
        return current, errs
    new = copy.deepcopy(current)
    offsets = patch.get("offsets")
    _patch_keys(new, {k: v for k, v in patch.items() if not (k == "offsets" and isinstance(v, dict))})
    if isinstance(offsets, dict):
        _set_or_drop(new, "offsets", _patch_keys(new.get("offsets"), offsets, list))
    return new, validate_marquee(new, "marquee")


def validate_panel_part(obj: dict[str, Any]) -> list[dict[str, Any]]:
    """Structural check of the panel keys of lumitron.json before compiling. Mirrors the panel's
    validate_config; unknown keys pass, as the panel ignores them (this includes the removed keys
    of an old file). The panel's own ``check_config`` is the authority when reachable."""
    non_neg = (lambda v: _num(v) and v >= 0, "must be a number >= 0")
    errs = _check(obj, {"fade_ms": non_neg, "low_heap_kb": non_neg, "status_led_level": (_unit, _UNIT_MSG)})
    if obj.get("overlays") is not None and not isinstance(obj["overlays"], dict):
        errs.append(_err("overlays", "must be an object"))
    sel = _section(errs, obj, "selection", "selection", "must be an object")
    if sel is not None:
        errs += _check(sel, {"scene": (lambda v: isinstance(v, str) and bool(v), "must be a scene name")}, "selection")
        overlays = _section(errs, sel, "overlays", "selection.overlays", "must be an object")
        clock = (overlays or {}).get("clock")
        if clock is not None and clock is not False:
            errs += validate_clock(clock, "selection.overlays.clock")
        marquee = (overlays or {}).get("marquee")
        if marquee is not None and marquee is not False:
            errs += validate_marquee(marquee, "selection.overlays.marquee")
    return errs + validate_settings_part(obj)


def validate_pc_part(pc: Any) -> list[dict[str, Any]]:
    """The daemon's own settings (unknown keys pass, for forward compatibility)."""
    if pc is None:
        return []
    if not isinstance(pc, dict):
        return [_err("pc", "must be an object")]
    text = (lambda v: v is None or isinstance(v, str), "must be a string")
    non_neg = (lambda v: _num(v) and v >= 0, "must be a number >= 0")
    errs = _check(pc, {
        "enabled": (lambda v: isinstance(v, bool), "must be true or false"),
        "host": text,
        "token": text,
        "device_id": (text[0], "must be a string or null"),
        **dict.fromkeys(("lease_s", "dim_fade_ms", "still_hold_s", "sleep_ack_timeout_s"), non_neg),
        "screen_scene": (text[0], "must be a scene name or null"),
    }, "pc")
    li = pc.get("lock_idle")
    if li is not None:
        errs += [_err("pc.lock_idle", _LOCK_IDLE_MSG)] if not isinstance(li, dict) else _lock_idle_errors(
            li, "pc.lock_idle", True)
    return errs


def validate_config(obj: Any) -> list[dict[str, Any]]:
    """Whole lumitron.json: PC part + structural panel part + compiled size. [] = OK."""
    if not isinstance(obj, dict):
        return [_err("", "lumitron.json must be a JSON object")]
    errs = validate_pc_part(obj.get("pc"))
    if "version" in obj and (isinstance(obj["version"], bool) or not isinstance(obj["version"], int)):
        errs.append(_err("version", "must be an integer"))
    errs += validate_panel_part(obj)
    n = len(panel_body(obj))
    if n > MAX_CONFIG_BYTES:
        errs.append(_err("", f"panel config is {n} bytes after compiling (max {MAX_CONFIG_BYTES})"))
    return errs


# --------------------------------------------------------------------------- user settings


def settings_view(obj: dict[str, Any]) -> dict[str, Any]:
    """The desired settings of a lumitron.json object, defaults filled in (``GET /lumitron/state``).

    Invalid values (a hand edit) show as the default; ``validate_config`` reports them.
    """
    d = copy.deepcopy(DEFAULT_SETTINGS)

    def sec(key: str) -> dict[str, Any]:
        v = obj.get(key)
        return v if isinstance(v, dict) else {}

    b = sec("brightness")
    for k in ("standard", "hdr"):
        if _unit(b.get(k)):
            d["brightness"][k] = float(b[k])
    for name, v in sec("scenes").items():
        if isinstance(name, str) and name and isinstance(v, dict):
            d["scenes"][name] = {k: (float(v[k]) if _unit(v.get(k)) else None) for k in ("brightness", "hdr")}
            d["scenes"][name]["clock"] = copy.deepcopy(v["clock"]) if isinstance(v.get("clock"), dict) else None
            if isinstance(v.get("marquee"), dict):
                d["scenes"][name]["marquee"] = copy.deepcopy(v["marquee"])
            if isinstance(v.get("params"), dict) and v["params"]:
                d["scenes"][name]["params"] = copy.deepcopy(v["params"])
    o = sec("orientation")
    for k in ("invert_x", "invert_y", "landscape"):
        if isinstance(o.get(k), bool):
            d["orientation"][k] = o[k]
    led = sec("status_led")
    level = led.get("level", obj.get("status_led_level"))
    if _unit(level):
        d["status_led"]["level"] = float(level)
    states = led.get("states") if isinstance(led.get("states"), dict) else {}
    for name, v in states.items():
        if name in LED_STATES and isinstance(v, dict):
            if _color(v.get("color")):
                d["status_led"]["states"][name]["color"] = list(v["color"])
            if name in LED_PULSE_STATES and _int_in(v.get("n"), 0, LED_MAX_N):
                d["status_led"]["states"][name]["n"] = v["n"]
    d["lock_idle"] = dict(PcSettings.from_dict(sec("pc")).lock_idle)
    return d


def _merge(dst: dict[str, Any], patch: dict[str, Any]) -> None:
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge(dst[k], v)
        else:
            dst[k] = copy.deepcopy(v)


def apply_settings_patch(cfg: dict[str, Any], patch: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Merge a partial settings update (``PUT /lumitron/settings``) into a lumitron.json object.

    Returns (new config, errors); the input is not modified. ``scenes.<name>: null`` drops a
    scene's overrides, a null field inside it means "use the global value".
    """
    if not isinstance(patch, dict) or not patch:
        return cfg, [_err("", "PUT a non-empty object of settings: " + ", ".join(SETTINGS_KEYS))]
    errs = _unknown(patch, SETTINGS_KEYS, "")
    errs += validate_settings_part(patch, strict=True)
    li = patch.get("lock_idle")
    if isinstance(li, dict):
        errs += _lock_idle_errors(li, "lock_idle", False) + _unknown(li, ("action", "level"), "lock_idle")
    elif li is not None:
        errs.append(_err("lock_idle", _LOCK_IDLE_MSG))
    errs += [_err(k, "must be an object") for k in SETTINGS_KEYS
             if k in patch and not isinstance(patch[k], dict) and not any(e["where"] == k for e in errs)]
    if errs:
        return cfg, errs
    new = copy.deepcopy(cfg)
    for key in ("brightness", "orientation", "status_led"):
        if key in patch:
            if not isinstance(new.get(key), dict):
                new[key] = {}
            _merge(new[key], patch[key])
    if "level" in patch.get("status_led", {}):
        new.pop("status_led_level", None)  # one source: status_led.level (pushed as both)
    if "scenes" in patch:
        scenes = new["scenes"] if isinstance(new.get("scenes"), dict) else {}
        for name, v in patch["scenes"].items():
            if v is None:
                _set_or_drop(scenes, name, {})
            else:
                cur_sc = scenes.get(name) if isinstance(scenes.get(name), dict) else {}
                params_patch = v.get("params") if "params" in v else None
                rest = {k: val for k, val in v.items() if k != "params"}
                updated = _patch_keys(cur_sc, rest)
                if "params" in v:
                    if params_patch is None:
                        updated.pop("params", None)
                    elif isinstance(params_patch, dict):
                        _set_or_drop(updated, "params", _patch_keys(updated.get("params"), params_patch))
                _set_or_drop(scenes, name, updated)
        _set_or_drop(new, "scenes", scenes)
    if "lock_idle" in patch:
        pc = new["pc"] if isinstance(new.get("pc"), dict) else {}
        cur = pc.get("lock_idle") if isinstance(pc.get("lock_idle"), dict) else {"action": "nothing"}
        pc["lock_idle"] = {**cur, **patch["lock_idle"]}
        new["pc"] = pc
    errs = validate_config(new)
    return (cfg, errs) if errs else (new, [])


# --------------------------------------------------------------------------- store


class ConfigStore:
    """lumitron.json on disk: whole-file sha and atomic writes."""

    def __init__(self, path: Path):
        self.path = path

    def read(self) -> bytes | None:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def sha(self) -> str | None:
        data = self.read()
        return None if data is None else file_sha(data)

    def load(self) -> dict[str, Any]:
        """{"config": obj | None, "sha": str | None, "error": str}."""
        try:
            data = self.read()
        except OSError as e:
            return {"config": None, "sha": None, "error": f"cannot read {self.path}: {e}"}
        if data is None:
            return {"config": None, "sha": None, "error": ""}
        try:
            obj = json.loads(data)
            if not isinstance(obj, dict):
                raise ValueError("top level must be an object")
        except ValueError as e:
            return {"config": None, "sha": file_sha(data), "error": f"invalid {self.path.name}: {e}"}
        return {"config": obj, "sha": file_sha(data), "error": ""}

    def load_writable(self) -> dict[str, Any]:
        """The current object to modify (``{}`` if there is no file); ConfigUnreadable if the file
        exists but cannot be read or parsed (never write over a hand edit blindly)."""
        d = self.load()
        if d["error"]:
            raise ConfigUnreadable(d["error"])
        return d["config"] or {}

    @staticmethod
    def dumps(obj: dict[str, Any]) -> bytes:
        return (json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")

    def _atomic_write(self, data: bytes) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        mode = 0o600  # always owner-only: it holds the panel token
        tmp = self.path.with_name(f".{self.path.name}.tmp-{os.getpid()}")
        # O_BINARY: on Windows a CRT fd opens in text mode and would write \r\n (breaking the sha)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), mode)
        try:
            if hasattr(os, "fchmod"):  # POSIX only; Windows has no file modes to keep
                os.fchmod(fd, mode)  # a leftover tmp file keeps its old mode otherwise
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

    def write(self, obj: dict[str, Any]) -> str:
        """Write ``obj`` (2-space JSON) atomically. Returns the new sha."""
        data = self.dumps(obj)
        self._atomic_write(data)
        return file_sha(data)
