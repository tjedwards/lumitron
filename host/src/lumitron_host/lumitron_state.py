"""Local persistence, asset metadata, manual dim, and config document API for Lumitron."""

from __future__ import annotations

import copy
import json
import logging
import math
import shutil
import time
from pathlib import Path
from typing import Any

from . import oslayer
from .lumitron_config import (
    LUMITRON_CONFIG_PATH,
    MARQUEE_KEYS,
    ConfigUnreadable,
    apply_clock_patch,
    apply_marquee_patch,
    apply_settings_patch,
    compile_panel_config,
    load_lumitron_file,
    validate_config,
)
from .lumitron_rules import Inputs
from .qrcode_svg import qr_data_uri
from .updates import panel_update_view

logger = logging.getLogger("lumitron_host.lumitron")

STATE_PATH = oslayer.current().paths.state_dir / "lumitron_state.json"  # Linux: ~/.cache/lumitron
ASSETS_DIR = Path(__file__).resolve().parent / "lumitron_assets"
TOKEN_MASK = "********"
PUSH_DEBOUNCE_S = 1.0
OVERLAY_DEFAULTS: dict[str, dict[str, Any]] = {
    "clock": {"layout": "row"},
    "marquee": {"anchor": "bottom", "style": "ticker"},
}
REPORTED_KEYS = (
    "scene", "playing", "scene_seq", "pending", "scene_error", "selection", "config_hash",
    "boot_id", "dim", "rail", "led", "overlays", "clock", "time_valid", "orientation",
    "cols", "rows", "version", "channel", "update",
)

_META_CACHE: tuple[Any, dict[str, dict[str, Any]]] = (None, {})


_WHY_TEXT = {
    "heap": "restarted itself (low memory)",
    "update": "restarted to install or roll back an update",
    "trial": "restarted (update trial without a working updater)",
    "crash": "crashed while starting",
}
_CAUSE_TEXT = {
    "wdt": "watchdog reset (the firmware hung)",
    "hard": "hard reset (a fatal error, or a reset from USB tools)",
    "soft": "soft reset (Ctrl-D at the REPL)",
    "deepsleep": "woke from deep sleep",
}


_STAGE_TEXT = {"load": "loading", "start": "starting", "play": "playing", "switch": "switching to"}
RESTARTS_KEEP = 50      # unexpected restarts kept in the state cache (the per-scene tally counts these)
_SEEN_KEEP = 20         # boot_ids already recorded: re-reading `diag` after an app restart never counts twice


def scene_text(sc: Any) -> str | None:
    """"loading aquarium (after forest)" from a {name, stage, from[, source]} scene record."""
    if not isinstance(sc, dict) or not isinstance(sc.get("name"), str) or not sc["name"]:
        return None
    stage = sc.get("stage")
    s = f"{_STAGE_TEXT.get(stage, 'on') if isinstance(stage, str) else 'on'} {sc['name']}"
    frm = sc.get("from")
    if isinstance(frm, str) and frm and frm != sc["name"]:
        s += f" (after {frm})"
    if sc.get("source") == "pc":
        s += ", as last seen by the PC"
    return s


def unexpected_restart(boot: Any) -> bool:
    """A restart worth tallying: a crash, the watchdog, a likely brownout, a low-memory restart or an
    unexplained hard reset. Updates, normal power-ons and REPL soft resets are expected."""
    if not isinstance(boot, dict):
        return False
    why, cause = boot.get("why"), boot.get("cause")
    if isinstance(why, str) and why:
        return why in ("heap", "exec") or why.startswith(("heap ", "exec ", "crash"))
    if cause == "power":
        return _int(boot.get("prev_up_s")) is not None   # RTC memory survived: a brownout, not a power cut
    return cause in ("wdt", "hard", "unknown")


def record_restart(cache: dict[str, Any], device: str, boot_id: int, diag: dict[str, Any],
                   version: Any = None, at: float | None = None) -> dict[str, int] | None:
    """Add an unexpected restart to the cache's per-scene log, once per boot_id. Returns the per-scene
    tally when this call recorded one, else None (expected restart, or this boot is already recorded)."""
    boot = diag.get("boot") if isinstance(diag.get("boot"), dict) else {}
    r = _restarts(cache)
    seen = r.get("seen") if isinstance(r.get("seen"), list) else []
    if boot_id in seen or not unexpected_restart(boot):
        return None
    cache["restarts"] = r  # replaces a malformed entry only once there is something to record
    sc = boot.get("prev_scene") if isinstance(boot.get("prev_scene"), dict) else {}
    log = list(restart_log(cache))
    log.append({
        "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() if at is None else at)),
        "device": device, "boot_id": boot_id, "cause": boot.get("cause"), "why": boot.get("why"),
        "scene": sc.get("name"), "stage": sc.get("stage"), "from": sc.get("from"), "source": sc.get("source", "panel") if sc else None,
        "prev_up_s": _int(boot.get("prev_up_s")), "prev_max_c": _int(boot.get("prev_max_c")), "version": version,
    })
    r["log"], r["seen"] = log[-RESTARTS_KEEP:], (seen + [boot_id])[-_SEEN_KEEP:]
    return restart_tally(cache)


def panel_mdns_hostname(device_id: Any) -> str | None:
    """Deterministic mDNS hostname matching firmware/lumitron_mdns.py (`lumitron-<last4hex>.local`)."""
    if isinstance(device_id, str) and len(device_id) >= 4:
        tail = "".join(c for c in device_id[-4:].lower() if "0" <= c <= "9" or "a" <= c <= "f")
        if tail:
            return f"lumitron-{tail}.local"
    return None


def _restarts(cache: dict[str, Any]) -> dict[str, Any]:
    """The cache's "restarts" entry, or a fresh one when it is missing or malformed (a hand-edited cache)."""
    r = cache.get("restarts")
    return r if isinstance(r, dict) else {}


def restart_log(cache: dict[str, Any]) -> list[Any]:
    """The logged unexpected restarts, oldest first ([] when missing or malformed)."""
    log = _restarts(cache).get("log")
    return log if isinstance(log, list) else []


def restart_tally(cache: dict[str, Any]) -> dict[str, int]:
    """Unexpected restarts per scene (most first); "unknown" when no scene was recorded."""
    counts: dict[str, int] = {}
    for e in restart_log(cache):
        sc = e.get("scene") if isinstance(e, dict) else None
        name = sc if isinstance(sc, str) and sc else "unknown"
        counts[name] = counts.get(name, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


# Chip temperature bands (the ESP32-S3's own sensor: rough, and well above room temperature at 240 MHz with Wi-Fi)
TEMP_WARM_C = 70   # from here: check the airflow around the board
TEMP_HOT_C = 85    # the module's maximum rated air temperature: expect crashes or brownouts


def temp_band(c: Any) -> str | None:
    """"normal", "warm" or "hot" for a chip temperature in C; None when there is no reading."""
    if _int(c) is None:
        return None
    return "hot" if c >= TEMP_HOT_C else "warm" if c >= TEMP_WARM_C else "normal"


def temp_view(diag: Any, at: Any = None) -> dict[str, Any]:
    """The live chip temperature for the Manager: now, hottest since boot, their bands and the band limits."""
    d = diag if isinstance(diag, dict) else {}
    c, mx = _int(d.get("temp_c")), _int(d.get("max_c"))
    return {"c": c, "max_c": mx, "band": temp_band(c), "max_band": temp_band(mx),
            "at": at if isinstance(at, (int, float)) and c is not None else None,
            "warm_c": TEMP_WARM_C, "hot_c": TEMP_HOT_C}


LOW_EXEC_KB = 16   # firmware lumitron_coord.LOW_EXEC_KB: the panel resets when its exec heap's largest block is below
HEALTH_STEP_S = 300  # the Manager's history charts: one point per 5 minutes
RESTART_WINDOWS_H = (1, 8, 24)


def restart_times(cache: dict[str, Any], device: str | None = None) -> list[float]:
    """Epoch times of the logged unexpected restarts (of `device`, when given), oldest first."""
    out = []
    for e in restart_log(cache):
        if device and e.get("device") not in (None, device):
            continue
        try:
            out.append(time.mktime(time.strptime(str(e.get("at")), "%Y-%m-%d %H:%M:%S")))
        except (ValueError, OverflowError):
            continue
    return sorted(out)


def restart_counts(cache: dict[str, Any], device: str | None = None, now: float | None = None) -> dict[str, int]:
    """Unexpected restarts in the last 1, 8 and 24 hours: {"1h": n, "8h": n, "24h": n}. Counted from the
    cache's log, which keeps the last RESTARTS_KEEP: a count at that size may be short."""
    now = time.time() if now is None else now
    ts = restart_times(cache, device)
    return {f"{h}h": sum(1 for t in ts if now - h * 3600 <= t <= now + 60) for h in RESTART_WINDOWS_H}


def health_view(log: Any, cache: dict[str, Any], device: str | None = None, now: float | None = None) -> dict[str, Any]:
    """GET /lumitron/health: the panel's last 24 h for the Manager. `history` has one point per HEALTH_STEP_S:
    [time, hottest C, lowest heap free KB, lowest exec-heap largest block KB] (null where not reported);
    `restart_at` the unexpected restarts in that window; `restarts` their counts per 1 / 8 / 24 h."""
    now = time.time() if now is None else now
    start = now - 24 * 3600
    buckets: dict[int, list[Any]] = {}
    for s in log if isinstance(log, (list, tuple)) else ():
        try:
            t, c, heap, ex = s
        except (TypeError, ValueError):
            continue
        if not isinstance(t, (int, float)) or t < start:
            continue
        b = buckets.setdefault(int(t // HEALTH_STEP_S), [None, None, None])
        for i, v, pick in ((0, _int(c), max), (1, _int(heap), min), (2, _int(ex), min)):
            if v is not None:
                b[i] = v if b[i] is None else pick(b[i], v)
    hist = [[k * HEALTH_STEP_S, c, None if h is None else h // 1024, None if e is None else e // 1024]
            for k, (c, h, e) in sorted(buckets.items())]
    return {"history": hist, "step_s": HEALTH_STEP_S, "now": now,
            "restart_at": [t for t in restart_times(cache, device) if t >= start],
            "restarts": restart_counts(cache, device, now),
            "warm_c": TEMP_WARM_C, "hot_c": TEMP_HOT_C, "low_exec_kb": LOW_EXEC_KB}


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _duration(s: int) -> str:
    if s < 120:
        return f"{s} s"
    m = s // 60
    if m < 120:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m:02d} min"
    return f"{h // 24} d {h % 24} h"


def describe_boot(diag: dict[str, Any]) -> str:
    """One log line from the panel's `diag` reply (protocol/PROTOCOL.md 4.2, firmware lumitron_diag.py):
    why it last started, how long and how warm its previous boot ran, its chip temperature now."""
    boot = diag.get("boot") if isinstance(diag.get("boot"), dict) else {}
    cause, why = boot.get("cause"), boot.get("why")
    prev_up, prev_t, prev_max = (_int(boot.get(k)) for k in ("prev_up_s", "prev_temp_c", "prev_max_c"))
    if isinstance(why, str) and why.startswith("crash "):
        what = f"crashed ({why[6:]})"
    elif isinstance(why, str) and why.startswith("heap "):
        what = f"restarted itself (low heap: {why[5:]})"
    elif isinstance(why, str) and why.startswith("exec "):
        what = f"restarted itself (low exec heap: {why[5:]})"
    elif isinstance(why, str) and why:
        what = _WHY_TEXT.get(why, f"restarted itself ({why})")
    elif cause == "power":
        # MicroPython reports a brownout as a power-on; RTC memory survives a dip but not a real power cut
        what = ("lost power briefly (likely a brownout: the supply dipped)" if prev_up is not None
                else "powered on (or a brownout deep enough to clear its memory)")
    elif isinstance(cause, str) and cause in _CAUSE_TEXT:
        what = _CAUSE_TEXT[cause]
    else:
        what = "reset cause unknown" if cause else "reset cause not reported"
    if (scene := scene_text(boot.get("prev_scene"))) is not None:
        what += f" while {scene}"
    up = _int(diag.get("up_s"))
    parts = [(f"booted {_duration(up)} ago: " if up is not None else "booted: ") + what]
    if prev_up is not None:
        prev = f"before that it ran {_duration(prev_up)}"
        if prev_t is not None:
            prev += f", chip {prev_t} C" + (f" (hottest {prev_max} C)" if prev_max is not None and prev_max != prev_t else "")
        parts.append(prev)
    now_t, max_t = _int(diag.get("temp_c")), _int(diag.get("max_c"))
    if now_t is not None:
        parts.append(f"chip now {now_t} C" + (f" (hottest {max_t} C)" if max_t is not None and max_t != now_t else ""))
    return "; ".join(parts)


def migrate_legacy_files(config_path: Path = LUMITRON_CONFIG_PATH, state_path: Path = STATE_PATH) -> None:
    """One-time copy of pre-Lumitron buddy*.json files, keeping originals as *.bak."""
    for new, old_name in ((config_path, "buddy.json"), (state_path, "buddy_state.json")):
        old = new.with_name(old_name)
        try:
            if new.exists() or not old.is_file():
                continue
            new.parent.mkdir(parents=True, exist_ok=True)
            tmp = new.with_name(new.name + ".tmp")
            shutil.copy2(old, tmp)
            tmp.replace(new)
            old.replace(old.with_name(old.name + ".bak"))
            logger.info("Migrated %s -> %s (old file kept as %s.bak)", old, new, old.name)
        except OSError as e:
            logger.warning("Could not migrate %s -> %s: %s", old, new, e)


def load_state_cache(path: Path = STATE_PATH) -> dict[str, Any]:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state_cache(cache: dict[str, Any], path: Path = STATE_PATH) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        logger.debug("Could not save %s: %s", path, e)


def load_scenes_meta(path: Path = ASSETS_DIR / "scenes_meta.json") -> dict[str, dict[str, Any]]:
    global _META_CACHE
    try:
        st = path.stat()
        sig = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _META_CACHE[0] == sig:
        return _META_CACHE[1]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        data = {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)} if isinstance(raw, dict) else {}
    except (OSError, ValueError) as e:
        logger.debug("Could not read %s: %s", path, e)
        data = {}
    _META_CACHE = (sig, data)
    return data


class LumitronApiMixin:
    """Manual dim cache, state/catalogue views, and lumitron.json REST mutations."""

    def _signature(self) -> tuple[int, int, int] | None:
        try:
            st = self.config_path.stat()
            return (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            return None

    def _adopt_own_write(self, *, debounce: bool = False) -> None:
        self._file_sig = self._signature()
        self._adopt_file(load_lumitron_file(self.config_path), log=False)
        if debounce:
            self._push_after = time.monotonic() + PUSH_DEBOUNCE_S
        self.kick()

    def _commit(self, cfg: dict[str, Any], *, debounce: bool = True) -> str:
        sha = self.store.write(cfg)
        self._adopt_own_write(debounce=debounce)
        return sha

    def scene_names(self) -> list[str] | None:
        if self.catalog is not None:
            return [str(s.get("name")) for s in self.catalog]
        scenes = self.panel.get("scenes")
        return [str(s) for s in scenes] if isinstance(scenes, list) else None

    # ------------------------------------------------------------------ manual dim
    def _load_manual(self) -> dict[str, dict[str, Any]]:
        raw = self.cache.get("manual")
        dim = raw.get("dim") if isinstance(raw, dict) else None
        if not isinstance(dim, dict) or not isinstance(dim.get("level"), (int, float)):
            return {}
        u = dim.get("until")
        if u is not None and (isinstance(u, bool) or not isinstance(u, (int, float)) or not math.isfinite(u)):
            return {}
        return {"dim": {"level": float(dim["level"]), "until": u}}

    def _save_manual(self) -> None:
        self.cache["manual"] = self.manual
        save_state_cache(self.cache, self.state_path)

    def active_manual(self) -> dict[str, dict[str, Any]]:
        dim = self.manual.get("dim")
        if dim is not None and dim.get("until") is not None and float(dim["until"]) <= time.time():
            self.manual.pop("dim", None)
            self._save_manual()
        return dict(self.manual)

    def set_manual_dim(self, level: float, for_s: float | None = None) -> None:
        until = None
        if for_s is not None:
            if not math.isfinite(float(for_s)) or float(for_s) <= 0:
                raise ValueError("for_s must be a finite number of seconds > 0")
            until = time.time() + float(for_s)
        self.manual["dim"] = {"level": max(0.0, min(1.0, float(level))), "until": until}
        self._save_manual()
        self.kick()

    def clear_manual_dim(self) -> None:
        self.manual.pop("dim", None)
        self._save_manual()
        self.kick()

    def manual_view(self) -> dict[str, Any]:
        dim = self.active_manual().get("dim")
        if dim is None:
            return {}
        until = dim.get("until")
        return {"dim": {**dim, "remaining_s": None if until is None else max(0, int(float(until) - time.time()))}}

    # ------------------------------------------------------------------ views
    def catalog_view(self) -> dict[str, Any]:
        meta = load_scenes_meta()
        if self.catalog is not None:
            base, source = self.catalog, "panel"
        elif isinstance(self.panel.get("scenes"), list):
            base, source = [{"name": str(n)} for n in self.panel["scenes"]], "state"
        else:
            base, source = [], "none"
        scenes = []
        for e in base:
            name = str(e.get("name"))
            m = meta.get(name, {})
            entry = {
                "name": name,
                "title": e.get("title") or m.get("title") or name,
                "kind": e.get("kind") or m.get("kind"),
                "color": m.get("color"),
                "thumb": f"lumitron_assets/{name}.png" if (ASSETS_DIR / f"{name}.png").exists() else None,
            }
            entry.update({k: e[k] for k in ("max_brightness", "hdr", "needs_pc") if k in e})
            opts = e.get("options") or m.get("options")
            if opts:
                entry["options"] = opts
            ors = e.get("orientations") or m.get("orientations")
            if ors:
                entry["orientations"] = list(ors)
            scenes.append(entry)
        scenes.sort(key=lambda s: (str(s["title"]).casefold(), s["name"]))  # the app lists scenes A-Z by title
        return {"scenes": scenes, "source": source}

    def pairing_state(self) -> str:
        """"ok": this PC has a pairing and the panel isn't refusing it; "none": no pairing saved yet (a new
        install); "refused": the panel answers but rejects this PC's token (another PC's panel, or one set up again
        since). The Manager turns the last two into "Pair over USB"."""
        if not (self.pc.device_id and self.pc.token):
            return "none"  # a panel with a token refuses us too: still a new install, not a lost pairing
        return "refused" if self.last_error == "bad token" else "ok"

    def unpaired_panel_view(self) -> dict[str, str] | None:
        """Another Lumitron answering BPONG on the LAN while our paired panel is offline."""
        if self.panel:
            return None
        up = getattr(self, "_unpaired_panel", None)
        if not up or time.monotonic() - up[2] > 90.0 or up[0] == self.pc.device_id:
            return None
        return {"device_id": up[0], "host": up[1]}

    def get_health(self) -> dict[str, Any]:
        """GET /lumitron/health (lumitron_state.health_view)."""
        dev = self._device() if self.panel or self.pong else None
        return health_view(getattr(self, "health_log", []), self.cache, None if dev == "?" else dev)

    def get_phone_qr(self) -> dict[str, Any]:
        """GET /lumitron/phone-qr (CSRF-guarded): URLs and SVG QR codes for the panel's local HTTP remote."""
        dev_id = (
            self.panel.get("device_id")
            or (self.pong.device_id if self.pong else None)
            or self.pc.device_id
        )
        hostname = panel_mdns_hostname(dev_id)
        ip = self.host or self.cache.get("last_host") or self.pc.fixed_host
        tok = self.pc.token or ""
        frag = f"#t={tok}" if tok else ""
        mdns_display = f"http://{hostname}/" if hostname else None
        ip_display = f"http://{ip}/" if ip else None
        mdns_url = (mdns_display + frag) if mdns_display else None
        ip_url = (ip_display + frag) if ip_display else None
        primary = mdns_url or ip_url
        return {
            "ok": bool(primary),
            "online": bool(self.panel),
            "hostname": hostname,
            "ip": ip,
            "has_token": bool(tok),
            "display_url": mdns_display or ip_display,
            "display_ip_url": ip_display,
            "url": primary,
            "ip_url": ip_url,
            "svg_data_uri": qr_data_uri(primary) if primary else None,
            "ip_svg_data_uri": qr_data_uri(ip_url) if ip_url else None,
        }

    def get_state(self) -> dict[str, Any]:
        inp = self.current_inputs() if self.started else Inputs()
        intent = self.resolve_now(inp)
        p, scene = self.panel, self.panel.get("scene")
        m = load_scenes_meta().get(scene, {}) if isinstance(scene, str) else {}
        sel: dict[str, Any] = {"scene": self.file.selection}
        if self.file.selection_overlays:
            sel["overlays"] = copy.deepcopy(self.file.selection_overlays)
        return {
            "enabled": self.pc.enabled and self.started,
            "host": self.host,
            "device_id": p.get("device_id") or (self.pong.device_id if self.pong else None),
            "suspended": self.suspended,
            "scene": scene,
            "scene_title": m.get("title") or scene,
            "selection": self.file.selection,
            "config_error": self.file.error,
            "intent": {"scene": intent.scene, "dim": intent.dim},
            "why": intent.why,
            "manual": self.manual_view(),
            "leases": {k: v[0] for k, v in self.keeper.sent.items()},
            "error": self.last_error,
            "pairing": self.pairing_state(),
            "unpaired_panel": self.unpaired_panel_view(),
            "reported": {**{k: p.get(k) for k in REPORTED_KEYS}, "online": bool(p)},
            "desired": {"selection": sel, "settings": self.file.settings},
            "switching": self.switch.view(),
            "push": {"pending": bool(p) and self._push_due(), "error": self.push_error or None},
            "orientation_preview": self.preview_view(),
            "update": panel_update_view(p),
            "diag": self.diag,
            "temp": temp_view(self.diag, getattr(self, "temp_at", None)),
            "restarts": {"by_scene": restart_tally(self.cache),
                         "recent": restart_log(self.cache)[-10:]},
        }

    # ------------------------------------------------------------------ config & selection API
    def config_get(self) -> dict[str, Any]:
        d = self.store.load()
        cfg = d.get("config")
        if isinstance(cfg, dict) and isinstance(cfg.get("pc"), dict) and cfg["pc"].get("token"):
            cfg = copy.deepcopy(cfg)
            cfg["pc"]["token"] = TOKEN_MASK
            d["config"] = cfg
        return d

    async def config_put(self, config: Any, base_sha: str | None) -> tuple[int, dict[str, Any]]:
        async with self._config_lock:
            cur = self.store.sha()
            if (base_sha or None) != cur:
                return 409, {"error": "lumitron.json changed since it was loaded", "sha": cur}
            if (isinstance(config, dict) and isinstance(config.get("pc"), dict)
                    and config["pc"].get("token") == TOKEN_MASK):
                prev = self.store.load().get("config") or {}
                config = copy.deepcopy(config)
                config["pc"]["token"] = prev.get("pc", {}).get("token", "") if isinstance(prev.get("pc"), dict) else ""
            if errors := validate_config(config):
                return 422, {"errors": errors}
            body = json.dumps(compile_panel_config(config), separators=(",", ":")).encode("utf-8")
            if self.host and self.panel and self.started:
                status, detail = await self._check_config(self.host, body)
                if status == "refused" and detail not in ("busy", "bad token"):
                    return 422, {"errors": [{"where": "panel", "error": detail}], "panel_check": "refused"}
                check = "skipped" if status in ("error", "refused") else status
            else:
                check = "skipped"
            if self.store.sha() != cur:
                return 409, {"error": "lumitron.json changed since it was loaded", "sha": self.store.sha()}
            new_sha = self._commit(config, debounce=False)
            logger.info("Lumitron config saved (%s -> %s, panel check %s)", cur, new_sha, check)
            return 200, {"ok": True, "sha": new_sha, "panel_check": check}

    def _write_selection(self, scene: str) -> None:
        cfg = self.store.load_writable()
        sel = cfg.get("selection") if isinstance(cfg.get("selection"), dict) else {}
        if sel.get("scene") != scene:
            cfg["selection"] = {**sel, "scene": scene}
            self._commit(cfg)

    async def select_scene(self, scene: str) -> dict[str, Any]:
        if not isinstance(scene, str) or not scene:
            raise ValueError("scene must be a scene name")
        names = self.scene_names()
        if names is not None and scene not in names:
            raise ValueError(f"the panel has no {scene!r} scene")
        async with self._config_lock:
            self._write_selection(scene)
        self.still_until = 0.0
        self.switch.user_select()
        self._hold.pop("switch", None)
        self.kick()
        logger.info("Lumitron selection: %s", scene)
        return self.get_state()

    def _overlay_state(self, cfg: dict[str, Any], name: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
        sel = copy.deepcopy(cfg["selection"]) if isinstance(cfg.get("selection"), dict) else {}
        ov = copy.deepcopy(sel["overlays"]) if isinstance(sel.get("overlays"), dict) else {}
        top_ov = cfg.get("overlays") if isinstance(cfg.get("overlays"), dict) else {}
        cached = (self.cache.get("overlay_cfg") or {}).get(name)
        fallback = next((v for v in (top_ov.get(name), cached) if isinstance(v, dict)), None)
        if fallback is None and name == "marquee":
            # Carry over any legacy scenes.marquee.params the first time the marquee overlay is enabled.
            sc = cfg.get("scenes") if isinstance(cfg.get("scenes"), dict) else {}
            mq_sc = sc.get("marquee") if isinstance(sc.get("marquee"), dict) else {}
            lp = mq_sc.get("params") if isinstance(mq_sc.get("params"), dict) else None
            if lp:
                carried = {k: copy.deepcopy(v) for k, v in lp.items() if k in MARQUEE_KEYS and v is not None}
                if carried:
                    fallback = {**OVERLAY_DEFAULTS["marquee"], **carried}
        return sel, ov, fallback

    async def select_overlay(self, overlay: str, show: bool) -> dict[str, Any]:
        if not isinstance(overlay, str) or overlay not in OVERLAY_DEFAULTS:
            raise ValueError(f"unknown overlay {overlay!r} (known: {', '.join(OVERLAY_DEFAULTS)})")
        if not isinstance(show, bool):
            raise ValueError("show must be true or false")
        async with self._config_lock:
            cfg = self.store.load_writable()
            sel, ov, fallback = self._overlay_state(cfg, overlay)
            if show:
                val: Any = ov[overlay] if isinstance(ov.get(overlay), dict) else copy.deepcopy(
                    fallback if fallback is not None else OVERLAY_DEFAULTS[overlay]
                )
            else:
                if isinstance(ov.get(overlay), dict):
                    self.cache.setdefault("overlay_cfg", {})[overlay] = copy.deepcopy(ov[overlay])
                    save_state_cache(self.cache, self.state_path)
                val = False
            if ov.get(overlay) != val or not isinstance(sel.get("overlays"), dict):
                ov[overlay] = val
                sel["overlays"] = ov
                cfg["selection"] = sel
                self._commit(cfg)
        logger.info("Lumitron overlay %s: %s", overlay, "on" if show else "off")
        return self.get_state()

    async def clock_put(self, patch: Any) -> tuple[int, dict[str, Any]]:
        """Partial clock patch. ``"scene": name`` in the body edits that scene's own options
        (``scenes.<name>.clock``, which replace the global ones there); the first such edit starts
        from a copy of the global options. Without it: the global options."""
        scene = None
        if isinstance(patch, dict) and "scene" in patch:
            patch = dict(patch)
            scene = patch.pop("scene")
            names = self.scene_names()
            if not isinstance(scene, str) or not scene:
                return 422, {"errors": [{"where": "scene", "error": "must be a scene name"}]}
            if names is not None and scene not in names:
                return 422, {"errors": [{"where": "scene", "error": f"the panel has no {scene!r} scene"}]}
        async with self._config_lock:
            try:
                cfg = self.store.load_writable()
            except ConfigUnreadable as e:
                return 409, {"error": f"{e}: fix lumitron.json by hand first"}
            sel, ov, fallback = self._overlay_state(cfg, "clock")
            cur = ov.get("clock")
            on = isinstance(cur, dict)
            base = cur if on else (
                fallback if cur is None else ((self.cache.get("overlay_cfg") or {}).get("clock") or {})
            )
            if scene is not None:
                return self._scene_clock_put(cfg, scene, base if isinstance(base, dict) else {}, patch)
            new, errors = apply_clock_patch(base if isinstance(base, dict) else {}, patch)
            if errors:
                return 422, {"errors": errors}
            if on:
                if new != cur:
                    ov["clock"] = new
                    sel["overlays"] = ov
                    cfg["selection"] = sel
                    self._commit(cfg)
            else:
                self.cache.setdefault("overlay_cfg", {})["clock"] = new
                save_state_cache(self.cache, self.state_path)
        return 200, self.get_state()

    def _scene_clock_put(self, cfg: dict[str, Any], scene: str, glob: dict[str, Any],
                         patch: Any) -> tuple[int, dict[str, Any]]:
        scenes = copy.deepcopy(cfg["scenes"]) if isinstance(cfg.get("scenes"), dict) else {}
        entry = scenes[scene] if isinstance(scenes.get(scene), dict) else {}
        own = entry.get("clock")
        new, errors = apply_clock_patch(own if isinstance(own, dict) else glob, patch)
        if errors:
            return 422, {"errors": [{**e, "where": f"scenes.{scene}.{e['where']}" if e["where"] else e["where"]}
                                    for e in errors]}
        if new != own:
            scenes[scene] = {**entry, "clock": new}
            cfg["scenes"] = scenes
            if errors := validate_config(cfg):
                return 422, {"errors": errors}
            self._commit(cfg)
        logger.info("Lumitron clock options for %s: %s", scene, "updated" if own is not None else "customized")
        return 200, self.get_state()

    async def marquee_put(self, patch: Any) -> tuple[int, dict[str, Any]]:
        """Partial marquee overlay patch. ``"scene": name`` edits that scene's own options
        (``scenes.<name>.marquee``); without it: global ``selection.overlays.marquee``."""
        scene = None
        if isinstance(patch, dict) and "scene" in patch:
            patch = dict(patch)
            scene = patch.pop("scene")
            names = self.scene_names()
            if not isinstance(scene, str) or not scene:
                return 422, {"errors": [{"where": "scene", "error": "must be a scene name"}]}
            if names is not None and scene not in names:
                return 422, {"errors": [{"where": "scene", "error": f"the panel has no {scene!r} scene"}]}
        async with self._config_lock:
            try:
                cfg = self.store.load_writable()
            except ConfigUnreadable as e:
                return 409, {"error": f"{e}: fix lumitron.json by hand first"}
            sel, ov, fallback = self._overlay_state(cfg, "marquee")
            cur = ov.get("marquee")
            on = isinstance(cur, dict)
            base = cur if on else (
                fallback if cur is None else ((self.cache.get("overlay_cfg") or {}).get("marquee") or {})
            )
            if scene is not None:
                return self._scene_marquee_put(cfg, scene, base if isinstance(base, dict) else {}, patch)
            new, errors = apply_marquee_patch(base if isinstance(base, dict) else {}, patch)
            if errors:
                return 422, {"errors": errors}
            if on:
                if new != cur:
                    ov["marquee"] = new
                    sel["overlays"] = ov
                    cfg["selection"] = sel
                    self._commit(cfg)
            else:
                self.cache.setdefault("overlay_cfg", {})["marquee"] = new
                save_state_cache(self.cache, self.state_path)
        return 200, self.get_state()

    def _scene_marquee_put(self, cfg: dict[str, Any], scene: str, glob: dict[str, Any],
                           patch: Any) -> tuple[int, dict[str, Any]]:
        scenes = copy.deepcopy(cfg["scenes"]) if isinstance(cfg.get("scenes"), dict) else {}
        entry = scenes[scene] if isinstance(scenes.get(scene), dict) else {}
        own = entry.get("marquee")
        new, errors = apply_marquee_patch(own if isinstance(own, dict) else glob, patch)
        if errors:
            return 422, {"errors": [{**e, "where": f"scenes.{scene}.{e['where']}" if e["where"] else e["where"]}
                                    for e in errors]}
        if new != own:
            scenes[scene] = {**entry, "marquee": new}
            cfg["scenes"] = scenes
            if errors := validate_config(cfg):
                return 422, {"errors": errors}
            self._commit(cfg)
        logger.info("Lumitron marquee options for %s: %s", scene, "updated" if own is not None else "customized")
        return 200, self.get_state()

    async def save_pairing(self, device_id: str, token: str) -> None:
        """"Set up panel": this PC's pc.device_id / pc.token (panel_setup.pairing_patch), under the config lock.
        Raises ConfigUnreadable when lumitron.json can't be parsed (never written over)."""
        from .panel_setup import pairing_patch

        async with self._config_lock:
            cfg = self.store.load_writable()
            new = pairing_patch(cfg, device_id, token)
            if new != cfg:
                self._commit(new, debounce=False)
        self._next_poll = 0.0
        self._unpaired_panel = None
        if getattr(self, "_next_probe", None) is not None:
            self._next_probe = 0.0
        if getattr(self, "_next_sweep", None) is not None:
            self._next_sweep = 0.0
        if getattr(self, "_sweep_every", None) is not None:
            from .lumitron import SWEEP_FIRST_S

            self._sweep_every = SWEEP_FIRST_S
        kick = getattr(self, "kick", None)
        if callable(kick):
            kick()

    async def settings_put(self, patch: Any) -> tuple[int, dict[str, Any]]:
        async with self._config_lock:
            try:
                cfg = self.store.load_writable()
            except ConfigUnreadable as e:
                return 409, {"error": f"{e}: fix lumitron.json by hand first"}
            new, errors = apply_settings_patch(cfg, patch)
            if errors:
                return 422, {"errors": errors}
            if new != cfg:
                self._commit(new)
        return 200, {"ok": True, "settings": self.file.settings}
