""""Set up panel" over USB: Wi-Fi, timezone and the LAN token into the panel's device.json, then pair this PC.

Recipient-facing (roadmap section 0 "Provisioning"): the raw REPL (panel_usb.py). Used by ``lumitron setup`` (cli.py)
and the Manager (daemon ``/lumitron/setup/*``).

A blank board (an ESP32-S3 not running MicroPython yet, ``probe`` says ``board.blank``) first gets Lumitron itself
when the request says ``install`` (panel_install.py): release -> image -> flash (esptool) -> install; then the
steps below run on the new firmware. Only such a board is ever erased.

Steps: connect -> check (board info; refuse old firmware / a corrupt device.json) -> wifi test (on the panel)
-> write device.json (atomic, verified) -> save the pairing on this PC -> reboot -> find on the LAN (BPONG
with the same device_id) -> check the token (``state``).

The Wi-Fi password is only ever a local variable / function argument here: never logged, never stored on a
job, never returned. The token goes to device.json and lumitron.json (0600) only.
"""

from __future__ import annotations

import asyncio
import calendar
import logging
import secrets
import string
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import panel_install as pi
from . import panel_usb
from .panel_usb import Panel, PanelUsbError

logger = logging.getLogger(__name__)

TOKEN_CHARS = set(string.ascii_letters + string.digits + "_-")
FIND_TIMEOUT_S = 90.0   # reset + Wi-Fi connect (12 s) + NTP + coordinator start, with margin
PAIR_TIMEOUT_S = 30.0   # state replies after the first BPONG (the control loop settles after boot)
INSTALL_STEPS = ("release", "image", "flash", "install")   # blank boards only (panel_install.py)
STEPS = INSTALL_STEPS + ("connect", "check", "wifi", "write", "save", "reboot", "find", "pair")

Progress = Callable[[str, str, str], None]   # (step, state: running/done/skipped/failed, detail)


class SetupError(Exception):
    """Stops the setup; the message is meant for the user."""


# --- values ---------------------------------------------------------------------------------------
def valid_token(v: Any) -> bool:
    return isinstance(v, str) and 16 <= len(v) <= 64 and all(c in TOKEN_CHARS for c in v)


def new_token() -> str:
    return secrets.token_urlsafe(16)  # 22 chars of [A-Za-z0-9_-]


def check_wifi(ssid: str, password: str) -> str | None:
    """None if usable (same rules as firmware devices.valid_wifi), else why not."""
    n, m = len(ssid.encode()), len(password.encode())
    if not 1 <= n <= 32:
        return "the network name must be 1 to 32 bytes"
    if m and not 8 <= m <= 64:
        return "a Wi-Fi password is 8 to 64 characters (leave it empty for an open network)"
    return None


def check_tz(offset_hours: Any, us_dst: Any) -> str | None:
    if isinstance(offset_hours, bool) or not isinstance(offset_hours, (int, float)):
        return "the timezone offset must be a number of hours"
    if not -12 <= offset_hours <= 14 or offset_hours * 4 != int(offset_hours * 4):
        return "the timezone offset must be -12..14 hours in quarter hours"
    if not isinstance(us_dst, bool):
        return "us_dst must be true or false"
    return None


def _us_switches(year: int) -> tuple[int, int]:
    """UTC timestamps at noon of the 2nd Sunday of March and the 1st Sunday of November."""
    def nth_sunday(month: int, n: int) -> int:
        first = calendar.weekday(year, month, 1)  # Mon=0
        return 1 + (6 - first) % 7 + 7 * (n - 1)
    return (calendar.timegm((year, 3, nth_sunday(3, 2), 12, 0, 0)),
            calendar.timegm((year, 11, nth_sunday(11, 1), 12, 0, 0)))


def default_tz(localtime: Callable[[float], time.struct_time] = time.localtime,
               now: float | None = None) -> tuple[float, bool]:
    """(standard UTC offset in hours, follows US DST rules) from this PC's timezone. Cross-platform:
    probes tm_isdst / tm_gmtoff (Windows has no IANA names)."""
    year = time.gmtime(now if now is not None else time.time()).tm_year
    jan = localtime(calendar.timegm((year, 1, 15, 12, 0, 0)))
    jul = localtime(calendar.timegm((year, 7, 15, 12, 0, 0)))
    std = min(jan.tm_gmtoff or 0, jul.tm_gmtoff or 0)
    day = 86400
    start, end = _us_switches(year)
    us = (not localtime(start - day).tm_isdst and localtime(start + day).tm_isdst > 0
          and localtime(end - day).tm_isdst > 0 and not localtime(end + day).tm_isdst)
    hours = round(std / 900) / 4
    return (max(-12.0, min(14.0, hours)), bool(us))


# --- hardware (profile + power) ------------------------------------------------------------------------
PROFILES = ("11x16", "21x31", "21x32")
LEDS = {"11x16": 11 * 16, "21x31": 21 * 32, "21x32": 21 * 33}   # incl. the sacrificial row (firmware devices.py)
LED_IDLE_MA, ESP_MA = 0.6, 120
POWER_KEYS = ("sense_pin", "usb_total_ma", "main_total_ma", "rail_default")
# Presets by box build: the person picks what they have, not GPIO numbers.
HARDWARE_PRESETS = [
    {"id": "box-a", "label": "Lumitron box (Molex + USB, sense on GP4)",
     "detail": "Full brightness on the PC's Molex power, dimmed on USB when the PC sleeps or the Molex is unplugged.",
     "power": {"sense_pin": 4, "usb_total_ma": 650}},
    {"id": "usb-only", "label": "USB power only",
     "detail": "No Molex sense: always stays inside what a USB port can supply.",
     "power": {"rail_default": "usb", "usb_total_ma": 650}},
    {"id": "own-supply", "label": "Its own 5 V supply",
     "detail": "No USB fallback. Set the supply's current below (2.5 A by default).",
     "power": {"rail_default": "main", "main_total_ma": 2500}},
]


def min_usb_ma(profile: str) -> int:
    """Below this the LEDs' idle draw plus the ESP32 use the whole USB budget and every frame blanks."""
    return int(LEDS.get(profile, LEDS["21x32"]) * LED_IDLE_MA + ESP_MA) + 50


def check_hardware(hw: Any, current_profile: str | None = None) -> tuple[dict[str, Any] | None, str]:
    """Validate {"profile": "21x32", "power": {...}} from the Manager. Returns (clean, "") or (None, why).
    The power dict replaces the board's whole "power" section (a preset is complete on its own)."""
    if not isinstance(hw, dict):
        return None, "hardware must be an object"
    profile = hw.get("profile", current_profile)
    if profile not in PROFILES:
        return None, f"profile must be one of {', '.join(PROFILES)}"
    power = hw.get("power")
    if not isinstance(power, dict) or not power or set(power) - set(POWER_KEYS):
        return None, f"power must use only {', '.join(POWER_KEYS)}"
    clean: dict[str, Any] = {}

    def num(key: str, lo: int, hi: int) -> str | None:
        v = power.get(key)
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            return f"{key} must be between {lo} and {hi}"
        clean[key] = int(v)
        return None

    sp = power.get("sense_pin")
    if sp is not None:
        if isinstance(sp, bool) or not isinstance(sp, int) or not 0 <= sp <= 48 or sp == 1:
            return None, "sense_pin must be a free GPIO (0-48, not GP1: that's the LED data pin)"
        clean["sense_pin"] = sp
    why = num("usb_total_ma", min_usb_ma(profile), 3000) or num("main_total_ma", 500, 20000)
    if why:
        return None, why + (f" (a {profile} panel needs at least {min_usb_ma(profile)} mA on USB)"
                            if why.startswith("usb") else "")
    rd = power.get("rail_default")
    if rd is not None:
        if rd not in ("main", "usb"):
            return None, 'rail_default must be "main" or "usb"'
        clean["rail_default"] = rd
    return {"profile": profile, "power": clean}, ""


def merge_device_json(existing: dict[str, Any] | None, ssid: str | None, password: str | None,
                      tz: tuple[float, bool] | None, token: str | None = None,
                      hardware: dict[str, Any] | None = None) -> tuple[dict[str, Any], str]:
    """New device.json: every existing key kept; wifi/tz replaced when given; ``hardware`` (checked by
    check_hardware) sets the profile and replaces the power section; control_token kept when valid,
    else ``token`` or a fresh one. Returns (object, token)."""
    out = dict(existing or {})
    if hardware is not None:
        out["profile"] = hardware["profile"]
        out["power"] = dict(hardware["power"])
    if ssid is not None:
        out["wifi"] = {"ssid": ssid, "password": password or ""}
    if tz is not None:
        out["tz"] = {"offset_hours": tz[0], "us_dst": tz[1]}
    tok = out.get("control_token")
    if not valid_token(tok):
        tok = token if valid_token(token) else new_token()
        out["control_token"] = tok
    return out, tok


# --- pairing on this PC -----------------------------------------------------------------------------
def pairing_patch(cfg: dict[str, Any], device_id: str, token: str) -> dict[str, Any]:
    """cfg with pc.device_id / pc.token set; a pinned pc.host goes back to "auto" (the panel's DHCP address
    may have changed; discovery by device_id finds it)."""
    from .discovery import is_broadcast_or_auto

    new = dict(cfg)
    pc = dict(new.get("pc") or {}) if isinstance(new.get("pc"), dict) else {}
    pc["device_id"] = device_id
    pc["token"] = token
    if not is_broadcast_or_auto(str(pc.get("host") or "")):
        pc["host"] = "auto"
    new["pc"] = pc
    return new


def save_pairing_file(path: Path, device_id: str, token: str) -> None:
    """For the CLI without a daemon: read-modify-write lumitron.json (0600)."""
    from .lumitron_config import ConfigStore

    store = ConfigStore(path)
    store.write(pairing_patch(store.load_writable(), device_id, token))


# --- the flow ----------------------------------------------------------------------------------------
@dataclass
class SetupRequest:
    port: str
    ssid: str | None = None          # None: keep the panel's Wi-Fi
    password: str | None = field(default=None, repr=False)
    tz: tuple[float, bool] | None = None   # None: keep the panel's timezone
    test_wifi: bool = True
    hardware: dict[str, Any] | None = None  # None: keep the panel's profile and power settings
    install: bool = False            # a blank board: erase it and install Lumitron first (needs hardware)
    channel: str = "stable"          # with install/reinstall: the release channel to install and follow
    reinstall: bool = False          # an existing board: full reset to the latest signed firmware (needs hardware)


@dataclass
class SetupResult:
    device_id: str
    version: str | None
    host: str | None = None
    paired: bool = False
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"device_id": self.device_id, "version": self.version, "host": self.host, "paired": self.paired,
                "message": self.message}


def hardware_info() -> dict[str, Any]:
    return {"presets": HARDWARE_PRESETS, "profiles": list(PROFILES), "min_usb_ma": {p: min_usb_ma(p) for p in PROFILES}}


def probe(port: str, transport: Any = None, scan: bool = True,
          current_pairing: tuple[str | None, str] | None = None) -> dict[str, Any]:
    """Board info (+ the networks it sees), then reset it so it isn't left halted. Blocking.
    A blank board (no MicroPython yet) isn't opened: ``board`` is ``{"blank": true, ...}``."""
    usb = pi.port_info(port)
    if usb is not None and pi.is_blank(usb):
        return {"board": {"blank": True, "device_id": None, "version": None, "supports_setup": False,
                          "usb_id": f"{usb.vid:04x}:{usb.pid:04x}", "description": usb.description},
                "networks": [], "hardware": hardware_info()}
    panel = Panel.open(port, transport)
    try:
        info = panel.info()
        if current_pairing is not None:
            pc_did, pc_tok = current_pairing
            paired = False
            if pc_did and pc_tok and info.get("device_id") == pc_did:
                try:
                    dev = panel.read_device_json()
                except PanelUsbError:
                    dev = None
                paired = bool(dev and dev.get("control_token") == pc_tok)
            info["paired"] = paired
        nets = panel.scan_wifi() if scan else []
    finally:
        panel.reset()
    return {"board": info, "networks": nets, "hardware": hardware_info()}


RESTART_KEYS = ("device_id", "version", "reset_cause", "uptime_ms", "power", "wifi_ssid", "wifi_networks")


def restart(port: str, transport: Any = None) -> dict[str, Any]:
    """"Restart panel" over USB: stop the app, read why it last reset, then reset it. Blocking.
    Never toggles DTR/RTS (on the S3's native USB that can land in the ROM bootloader). A board that is wedged
    (USB enumerated, no REPL) raises PanelUsbError: only hard_restart() or unplugging it helps then."""
    panel = Panel.open(port, transport)
    try:
        info = panel.info()
    finally:
        panel.reset()
    return {"board": {k: info.get(k) for k in RESTART_KEYS}}


def hard_restart(port: str, transport: Any = None, *,
                 find_ports: Callable[[], list[Any]] | None = None,
                 run_hard_reset: Callable[[str], None] | None = None,
                 wait_mp: Callable[..., str | None] | None = None) -> dict[str, Any]:
    """"Hard restart panel" over USB: recovers a board stuck in ROM download mode (303a:1001) via esptool's
    hardware RTS reset, or forces a reset on a MicroPython port (raw REPL reset, falling back to esptool)."""
    usb = pi.port_info(port, find_ports)
    if usb is not None and pi.is_blank(usb):
        try:
            pi.hard_reset(port, run=run_hard_reset)
        except pi.InstallError as e:
            raise PanelUsbError(str(e)) from e
        mp_port = (wait_mp or pi.wait_for_micropython)(timeout_s=10.0, find_ports=find_ports)
        if mp_port is None:
            raise PanelUsbError(
                "hard reset ran, but the board stayed in bootloader mode (it may have no Lumitron firmware yet: "
                "use Set up panel in the Manager to install it)"
            )
        return {"method": "esptool", "port": mp_port, "board": {}}

    try:
        panel = Panel.open(port, transport)
        panel.reset()
        return {"method": "repl", "port": port, "board": {}}
    except PanelUsbError:
        try:
            pi.hard_reset(port, run=run_hard_reset)
        except pi.InstallError as e:
            raise PanelUsbError(str(e)) from e
        return {"method": "esptool", "port": port, "board": {}}


def rollback(port: str, transport: Any = None) -> dict[str, Any]:
    """"Roll back panel" over USB: previous firmware slot, automatic updates held until a manual "Update now"
    (protocol/OTA.md section 5, the BOOT button's recovery), then reset. Blocking."""
    panel = Panel.open(port, transport)
    try:
        res = panel.rollback()
    finally:
        panel.reset()
    if not res.get("ok"):
        raise PanelUsbError(str(res.get("problem") or "the panel refused the roll back"))
    return res


def _percent(progress: Progress, step: str, what: str) -> Callable[[int, int], None]:
    last = [-1]

    def cb(done: int, total: int) -> None:
        pct = int(done * 100 / total) if total else 0
        if pct // 5 != last[0]:
            last[0] = pct // 5
            progress(step, "running", f"{what} {pct}%")
    return cb


def install_phase(req: SetupRequest, progress: Progress, transport: Any = None) -> str:
    """Blocking: put Lumitron on a blank board (panel_install.py). Returns the board's MicroPython port.
    Refuses (nothing erased) unless the port is an Espressif board that isn't running MicroPython."""
    usb = pi.port_info(req.port)
    if usb is None or not pi.is_blank(usb):
        raise SetupError(f"{req.port} is not a blank ESP32 board (it is missing or already runs MicroPython): "
                         "nothing was erased")
    try:
        progress("release", "running", req.channel)
        rel = pi.fetch_release(req.channel, progress=_percent(progress, "release", "downloading"))
        progress("release", "done", f"Lumitron {rel.version} ({rel.channel})")
        mp = rel.manifest["micropython"]
        progress("image", "running", f"MicroPython {mp['version']}")
        image = pi.fetch_micropython(rel, progress=_percent(progress, "image", f"MicroPython {mp['version']}"))
        progress("image", "done", f"MicroPython {mp['version']} ({mp['build']}), verified")
        progress("flash", "running", "erasing and writing the board (about a minute)")
        pi.flash(req.port, image)
        port = pi.wait_for_micropython()
        if port is None:
            raise SetupError("the board did not come back after the flash: unplug it, plug it back in, then run the "
                             "setup again (it will skip straight to the install)")
        progress("flash", "done", f"MicroPython {mp['version']} on {port}")
        progress("install", "running", f"Lumitron {rel.version}")
        try:
            panel = Panel.open(port, transport)
        except PanelUsbError as e:
            raise SetupError(str(e)) from e
        try:
            pi.install_release(panel, rel, progress=_percent(progress, "install", f"Lumitron {rel.version}"))
        except PanelUsbError as e:
            raise SetupError(f"installing Lumitron failed: {e}") from e
        finally:
            panel.close()
        progress("install", "done", f"Lumitron {rel.version} ({rel.channel})")
        return port
    except pi.InstallError as e:
        raise SetupError(str(e)) from e


def reinstall_phase(req: SetupRequest, progress: Progress, transport: Any = None) -> str:
    """Blocking: full reset of an existing board to the latest signed release (panel_install.py).
    If MicroPython already matches the release, wipes flash storage and reinstalls over the raw REPL;
    otherwise enters the ROM bootloader, flashes MicroPython, then installs. If the board is already
    blank (ROM bootloader), delegates to install_phase."""
    usb = pi.port_info(req.port)
    if usb is not None and pi.is_blank(usb):
        return install_phase(req, progress, transport)
    try:
        progress("release", "running", req.channel)
        rel = pi.fetch_release(req.channel, progress=_percent(progress, "release", "downloading"))
        progress("release", "done", f"Lumitron {rel.version} ({rel.channel})")
        m = rel.manifest
        mp = m["micropython"]
        try:
            panel = Panel.open(req.port, transport)
        except PanelUsbError as e:
            raise SetupError(str(e)) from e
        try:
            rt = pi.board_runtime(panel)
            have = (rt.get("mpy"), rt.get("version"), rt.get("build"))
            want = (m["mpy"], mp["version"], mp["build"])
            if have == want:
                progress("image", "skipped", f"MicroPython {mp['version']} already installed")
                progress("flash", "running", "wiping the board's storage")
                pi.wipe_filesystem(panel)
                progress("flash", "done", "board storage wiped")
                progress("install", "running", f"Lumitron {rel.version}")
                pi.install_release(panel, rel, progress=_percent(progress, "install", f"Lumitron {rel.version}"))
                panel.close()
                progress("install", "done", f"Lumitron {rel.version} ({rel.channel})")
                return req.port
        except PanelUsbError as e:
            panel.reset()
            raise SetupError(f"resetting Lumitron failed: {e}") from e
        except BaseException:
            panel.close()
            raise
        # MicroPython build/version differs: download the pinned image, enter bootloader, flash and install
        progress("image", "running", f"MicroPython {mp['version']}")
        try:
            image = pi.fetch_micropython(rel, progress=_percent(progress, "image", f"MicroPython {mp['version']}"))
        except BaseException:
            panel.reset()
            raise
        progress("image", "done", f"MicroPython {mp['version']} ({mp['build']}), verified")
        progress("flash", "running", "switching the board to flashing mode")
        try:
            panel.enter_bootloader()
        except PanelUsbError as e:
            raise SetupError("could not switch the board to flashing mode automatically: unplug it, hold its "
                             "BOOT button while plugging it back in, then run setup again") from e
        boot_port = pi.wait_for_bootloader()
        if boot_port is None:
            raise SetupError("the board did not enter flashing mode: unplug it, hold its BOOT button while "
                             "plugging it back in, then run setup again")
        progress("flash", "running", "erasing and writing the board (about a minute)")
        pi.flash(boot_port, image)
        port = pi.wait_for_micropython()
        if port is None:
            raise SetupError("the board did not come back after the flash: unplug it, plug it back in, then run the "
                             "setup again")
        progress("flash", "done", f"MicroPython {mp['version']} on {port}")
        progress("install", "running", f"Lumitron {rel.version}")
        try:
            panel2 = Panel.open(port, transport)
        except PanelUsbError as e:
            raise SetupError(str(e)) from e
        try:
            pi.install_release(panel2, rel, progress=_percent(progress, "install", f"Lumitron {rel.version}"))
        except PanelUsbError as e:
            raise SetupError(f"installing Lumitron failed: {e}") from e
        finally:
            panel2.close()
        progress("install", "done", f"Lumitron {rel.version} ({rel.channel})")
        return port
    except pi.InstallError as e:
        raise SetupError(str(e)) from e


def usb_phase(req: SetupRequest, progress: Progress,
              transport: Any = None) -> tuple[Panel, dict[str, Any], str, str | None]:
    """Blocking USB part: connect, check, test Wi-Fi, write device.json. Returns (panel, info, token, test ip)
    with the panel still halted at the raw REPL: the caller saves the pairing, then calls panel.reset().
    On any error the panel is reset here."""
    progress("connect", "running", req.port)
    try:
        panel = Panel.open(req.port, transport)
    except PanelUsbError as e:
        raise SetupError(str(e)) from e
    try:
        progress("connect", "done", req.port)
        progress("check", "running", "")
        info = panel.info()
        if not info.get("supports_setup"):
            raise SetupError(f"the panel runs firmware {info.get('version') or 'unknown'}, which predates USB setup: "
                             "let it update first (or ask whoever built it)")
        existing = panel.read_device_json()  # raises on a corrupt file: never overwritten blindly
        progress("check", "done", f"{info.get('device_id')} firmware {info.get('version')}")
        test_ip = None
        if req.ssid is not None and req.test_wifi:
            progress("wifi", "running", req.ssid)
            r = panel.test_wifi(req.ssid, req.password or "")
            if not r.get("ok"):
                problem = r.get("problem")
                hint = " (check the name; only 2.4 GHz Wi-Fi networks work)" if problem == "network not found" else ""
                raise SetupError(f"the panel could not join {req.ssid!r}: {problem}{hint}")
            test_ip = r.get("ip") or None
            progress("wifi", "done", f"joined {req.ssid}")
        else:
            progress("wifi", "skipped", "")
        progress("write", "running", "device.json")
        hw = None
        if req.hardware is not None:   # re-checked against the board's own profile
            hw, why = check_hardware(req.hardware, (existing or {}).get("profile") or info.get("profile"))
            if hw is None:
                raise SetupError(why)
        new, token = merge_device_json(existing, req.ssid, req.password, req.tz, hardware=hw)
        if req.install or req.reinstall:   # follow the channel it was installed from
            new["channel"] = req.channel
        if existing is not None and new == existing:
            progress("write", "skipped", "settings unchanged")
        else:
            panel.write_device_json(new)
            progress("write", "done", "device.json saved and verified")
        return panel, info, token, test_ip
    except BaseException as e:
        panel.reset()
        if isinstance(e, PanelUsbError):
            raise SetupError(str(e)) from e
        raise


async def find_and_pair(device_id: str, token: str, first: str | None, progress: Progress,
                        timeout: float = FIND_TIMEOUT_S, client_factory: Any = None) -> str | None:
    """Wait for BPONG from device_id (candidates first, then the /24), then check the token with ``state``.
    Returns the panel's IP, or None on timeout."""
    from .discovery import neighbour_ips
    from .lumitron_client import LumitronClient, LumitronError

    progress("find", "running", "waiting for the panel on the network")
    mk = client_factory or LumitronClient
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    found: str | None = None
    async with mk(token) as client:
        sweep = False
        while loop.time() < end and found is None:
            cands = [first] if first else []
            try:
                cands += [ip for ip in neighbour_ips() if ip not in cands]
            except Exception:
                pass
            pongs = await client.discover(cands, sweep=sweep, wait_s=1.5)
            found = next((ip for ip, p in pongs.items() if p.device_id == device_id), None)
            sweep = not sweep  # alternate: quick candidates, then a /24 sweep
        if found is None:
            progress("find", "failed", "the panel did not show up on the network")
            return None
        progress("find", "done", found)
        progress("pair", "running", found)
        # right after boot the panel answers BPONG before its control loop settles (Wi-Fi/NTP): keep asking
        pair_end = loop.time() + PAIR_TIMEOUT_S
        while True:
            try:
                r = await client.request(found, "state", timeout=1.0, tries=3)
                break
            except LumitronError as e:
                if loop.time() >= pair_end:
                    progress("pair", "failed", str(e))
                    return None
                await asyncio.sleep(1.0)
        if not r.get("ok"):
            progress("pair", "failed", str(r.get("error") or "refused"))
            return None
        progress("pair", "done", f"paired with {device_id} at {found}")
    return found


async def run_setup(req: SetupRequest, progress: Progress,
                    save_pairing: Callable[[str, str], Awaitable[None]],
                    transport: Any = None, find_timeout: float = FIND_TIMEOUT_S,
                    client_factory: Any = None, cli_hint: bool = True) -> SetupResult:
    """The whole flow. ``save_pairing(device_id, token)`` persists the pairing (file or daemon)."""
    running: list[str] = []
    outer = progress

    def progress(step: str, state: str, detail: str) -> None:  # noqa: F811 - tracks the step in flight
        if state == "running":
            running[:] = [step]
        elif running == [step]:
            running.clear()
        outer(step, state, detail)

    try:
        return await _run_setup(req, progress, save_pairing, transport, find_timeout, client_factory, cli_hint)
    except BaseException as e:
        if running:  # the step that failed shows as failed, not stuck "running"
            outer(running[0], "failed", str(e) if isinstance(e, (SetupError, PanelUsbError)) else "error")
        raise


async def _run_setup(req: SetupRequest, progress: Progress, save_pairing: Callable[[str, str], Awaitable[None]],
                     transport: Any, find_timeout: float, client_factory: Any,
                     cli_hint: bool = True) -> SetupResult:
    if req.ssid is not None:
        why = check_wifi(req.ssid, req.password or "")
        if why:
            raise SetupError(why)
    if req.tz is not None:
        why = check_tz(*req.tz)
        if why:
            raise SetupError(why)
    if req.install or req.reinstall:
        if req.hardware is None:
            raise SetupError("a new board needs its panel size and power settings")
        if req.channel not in ("stable", "beta"):
            raise SetupError('channel must be "stable" or "beta"')
        if req.reinstall:
            req.port = await asyncio.to_thread(reinstall_phase, req, progress, transport)
        else:
            req.port = await asyncio.to_thread(install_phase, req, progress, transport)
    panel, info, token, test_ip = await asyncio.to_thread(usb_phase, req, progress, transport)
    device_id = str(info.get("device_id") or "")
    try:
        progress("save", "running", "")
        await save_pairing(device_id, token)  # before the reboot: a later timeout can't lose the token
        progress("save", "done", "this PC now knows the panel's token")
    except Exception as e:
        progress("save", "failed", str(e))
        raise SetupError(f"the panel is set up, but saving the pairing on this PC failed: {e}") from e
    finally:
        progress("reboot", "running", "")
        await asyncio.to_thread(panel.reset)
        progress("reboot", "done", "the panel is restarting")
    host = await find_and_pair(device_id, token, test_ip, progress, find_timeout, client_factory)
    res = SetupResult(device_id, info.get("version"), host, host is not None)
    if host:
        res.message = f"Panel {device_id} is set up and paired ({host})."
    elif cli_hint:
        res.message = ("The settings are saved, but the panel did not answer on the network yet. Check its status "
                       "light, then run `lumitron setup --pair-only` (no USB needed).")
    else:
        firewall = ("Windows Firewall allows Lumitron on Private networks and " if sys.platform == "win32" else "")
        res.message = ("The settings are saved, but the panel has not answered on the network yet. Check that "
                       f"{firewall}the PC and panel are on the same home network (not a guest network), then click "
                       '"Look for the panel again".')
    return res


async def pair_only(device_id: str, token: str, progress: Progress, find_timeout: float = FIND_TIMEOUT_S,
                    client_factory: Any = None) -> str | None:
    return await find_and_pair(device_id, token, None, progress, find_timeout, client_factory)


def port_choices() -> list[dict[str, Any]]:
    return [p.to_dict() for p in panel_usb.find_ports()]


# --- daemon service (/lumitron/setup/*) ----------------------------------------------------------------
LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")


def local_request_problem(method: str, headers: dict[str, str]) -> str | None:
    """Refuse what a web page could send to the loopback API (CSRF / DNS rebinding): any Origin, a cross-site
    Sec-Fetch-Site, a non-local Host, and (on non-GET/HEAD) missing X-Lumitron or a non-JSON POST body."""
    if "origin" in headers:
        return "cross-origin requests are not allowed"
    sfs = headers.get("sec-fetch-site", "").strip().lower()
    if sfs and sfs not in ("none", "same-origin"):
        return "cross-site requests are not allowed"
    host = headers.get("host", "").strip().lower()
    name = host.rsplit(":", 1)[0] if host and not host.endswith("]") else host
    if host and name not in LOCAL_HOSTS:
        return "bad Host header"
    if method not in ("GET", "HEAD") and not headers.get("x-lumitron", "").strip():
        return "X-Lumitron header required"
    if method == "POST" and not headers.get("content-type", "").lower().startswith("application/json"):
        return "Content-Type must be application/json"
    return None


_POWER_CYCLE_HINT = ("Shut the PC down and switch it off at the wall (or the power supply switch) for 10 seconds, "
                     "then start it again")


class SetupService:
    """One setup job at a time; its status never contains the Wi-Fi password."""

    def __init__(self, save_pairing: Callable[[str, str], Awaitable[None]],
                 current_pairing: Callable[[], tuple[str | None, str]], transport_factory: Any = None,
                 client_factory: Any = None, find_timeout: float = FIND_TIMEOUT_S):
        self.save_pairing = save_pairing
        self.current_pairing = current_pairing
        self.transport_factory = transport_factory  # tests: port -> fake serial
        self.client_factory = client_factory
        self.find_timeout = find_timeout
        self.state = "idle"
        self.steps: dict[str, dict[str, str]] = {}
        self.result: dict[str, Any] | None = None
        self.error = ""
        self._task: asyncio.Task[None] | None = None
        self._usb = asyncio.Lock()

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "steps": [{"name": n, **self.steps[n]} for n in STEPS if n in self.steps],
                "result": self.result, "error": self.error}

    def _progress(self, step: str, state: str, detail: str) -> None:
        self.steps[step] = {"state": state, "detail": detail}
        logger.info("Set up panel: %s %s %s", step, state, detail if step != "wifi" else "")

    def _transport(self, port: str) -> Any:
        return self.transport_factory(port) if self.transport_factory else None

    async def restart_usb_panel(self, ports: Callable[[], list[Any]] | None = None) -> tuple[bool, str]:
        """Tray "Restart panel": the first Espressif board on USB. Returns (ok, message for the log/toast)."""
        if self.busy or self._usb.locked():
            return False, "a panel setup is running"
        found = [p for p in await asyncio.to_thread(ports or panel_usb.find_ports) if p.espressif]
        if not found:
            return False, "no Lumitron panel on USB"
        if pi.is_blank(found[0]):
            return False, (f"the board on {found[0].device} is in bootloader mode (or has no firmware yet): "
                           "try Hard restart panel, or use Set up panel in the Manager to install firmware")
        async with self._usb:
            try:
                res = await asyncio.to_thread(restart, found[0].device, self._transport(found[0].device))
            except PanelUsbError as e:
                return False, f"{e}. {_POWER_CYCLE_HINT}"
        b = res["board"]
        return True, f"restarted {b.get('device_id') or 'the panel'} (it last started after a {b.get('reset_cause')} reset)"

    async def hard_restart_usb_panel(self, ports: Callable[[], list[Any]] | None = None) -> tuple[bool, str]:
        """Tray "Hard restart panel": hardware-reset the first Espressif board on USB (works from ROM bootloader)."""
        if self.busy or self._usb.locked():
            return False, "a panel setup is running"
        found = [p for p in await asyncio.to_thread(ports or panel_usb.find_ports) if p.espressif]
        if not found:
            return False, "no Lumitron panel on USB"
        async with self._usb:
            try:
                res = await asyncio.to_thread(
                    hard_restart, found[0].device, self._transport(found[0].device), find_ports=ports,
                )
            except PanelUsbError as e:
                return False, f"{e}. {_POWER_CYCLE_HINT}"
        if res.get("method") == "esptool":
            return True, "hard-restarted out of bootloader mode; give it a minute to rejoin Wi-Fi"
        return True, "hard-restarted over USB; give it a minute to rejoin Wi-Fi"

    async def http(self, method: str, path: str, raw: bytes, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
        import json

        why = local_request_problem(method, headers)
        if why:
            return 403, {"error": why}
        routes = {"/lumitron/setup/ports": "GET", "/lumitron/setup/status": "GET", "/lumitron/setup/probe": "POST",
                  "/lumitron/setup/apply": "POST", "/lumitron/setup/pair": "POST",
                  "/lumitron/setup/restart": "POST", "/lumitron/setup/rollback": "POST"}
        if path not in routes:
            return 404, {"error": f"no such endpoint {path}"}
        if method != routes[path]:
            return 405, {"error": f"{path} takes {routes[path]}"}
        try:
            data = json.loads(raw.decode("utf-8")) if raw.strip() else {}
        except (ValueError, UnicodeDecodeError):
            return 400, {"error": "invalid JSON body"}
        if not isinstance(data, dict):
            return 400, {"error": "the body must be a JSON object"}
        if path == "/lumitron/setup/ports":
            return 200, {"ports": await asyncio.to_thread(port_choices)}
        if path == "/lumitron/setup/status":
            return 200, self.status()
        if self.busy or self._usb.locked():
            return 409, {"error": "a panel setup is already running", **self.status()}
        if path == "/lumitron/setup/probe":
            port = data.get("port")
            if not isinstance(port, str) or not port:
                return 400, {"error": 'POST {"port": "..."}'}
            async with self._usb:
                try:
                    return 200, await asyncio.to_thread(
                        probe, port, self._transport(port), bool(data.get("scan", True)), self.current_pairing()
                    )
                except PanelUsbError as e:
                    return 502, {"error": str(e)}
        if path == "/lumitron/setup/restart":
            port = data.get("port")
            if not isinstance(port, str) or not port:
                return 400, {"error": 'POST {"port": "..."}'}
            hard = bool(data.get("hard"))
            async with self._usb:
                try:
                    if hard:
                        res = await asyncio.to_thread(hard_restart, port, self._transport(port))
                    else:
                        res = await asyncio.to_thread(restart, port, self._transport(port))
                except PanelUsbError as e:
                    logger.warning("%s panel over USB: %s", "Hard-restart" if hard else "Restart", e)
                    return 502, {"error": f"{e}. {_POWER_CYCLE_HINT}."}
            if hard:
                logger.info("Hard-restarted panel over USB (%s, method=%s)", port, res.get("method"))
            else:
                logger.info("Restart panel over USB: %s (last reset: %s)", res["board"].get("device_id"),
                            res["board"].get("reset_cause"))
            return 200, res
        if path == "/lumitron/setup/rollback":
            port = data.get("port")
            if not isinstance(port, str) or not port:
                return 400, {"error": 'POST {"port": "..."}'}
            async with self._usb:
                try:
                    res = await asyncio.to_thread(rollback, port, self._transport(port))
                except PanelUsbError as e:
                    return 502, {"error": str(e)}
            logger.info("Roll back panel over USB: %s -> %s (updates held)", res.get("from"), res.get("to"))
            return 200, res
        if path == "/lumitron/setup/pair":
            device_id, token = self.current_pairing()
            if not device_id or not token:
                return 409, {"error": "this PC has no panel pairing yet: run the USB setup first"}
            self._start(self._pair_job(device_id, token))
            return 202, self.status()
        req, why = self._request(data)
        if req is None:
            return 400, {"error": why}
        self._start(self._apply_job(req))
        return 202, self.status()

    @staticmethod
    def _request(data: dict[str, Any]) -> tuple[SetupRequest | None, str]:
        port = data.get("port")
        if not isinstance(port, str) or not port:
            return None, "port is required"
        ssid = data.get("ssid")
        password = data.get("password", "")
        if ssid is not None and (not isinstance(ssid, str) or not isinstance(password, str)):
            return None, "ssid and password must be strings"
        tz = None
        if data.get("tz_offset") is not None:
            tz = (data.get("tz_offset"), data.get("us_dst", False))
            why = check_tz(*tz)
            if why:
                return None, why
        if ssid is not None:
            why = check_wifi(ssid, password)
            if why:
                return None, why
        hw = data.get("hardware")
        if hw is not None:
            if not isinstance(hw, dict) or not hw.get("profile"):
                return None, "hardware needs a profile"
            _, why = check_hardware(hw)
            if why:
                return None, why
        install = data.get("install", False)
        reinstall = data.get("reinstall", False)
        channel = data.get("channel", "stable")
        if not isinstance(install, bool):
            return None, "install must be true or false"
        if not isinstance(reinstall, bool):
            return None, "reinstall must be true or false"
        if (install or reinstall) and hw is None:
            return None, "a new board needs hardware (panel size and power)"
        if reinstall and ssid is None:
            return None, "a full reset needs a Wi-Fi network"
        if channel not in ("stable", "beta"):
            return None, 'channel must be "stable" or "beta"'
        return SetupRequest(port, ssid, password if ssid is not None else None, tz,  # type: ignore[arg-type]
                            bool(data.get("test_wifi", True)), hw, install, channel, reinstall), ""

    def _start(self, coro: Awaitable[None]) -> None:
        self.state, self.steps, self.result, self.error = "running", {}, None, ""
        self._task = asyncio.ensure_future(coro)

    async def _apply_job(self, req: SetupRequest) -> None:
        try:
            async with self._usb:
                res = await run_setup(req, self._progress, self.save_pairing, self._transport(req.port),
                                      self.find_timeout, self.client_factory, cli_hint=False)
            self.result = res.to_dict()
            self.state = "done" if res.paired else "failed"
            self.error = "" if res.paired else res.message
        except SetupError as e:
            self.state, self.error = "failed", str(e)
        except Exception as e:  # never leave the job "running"
            logger.exception("Set up panel failed")
            self.state, self.error = "failed", f"unexpected error: {e}"
        finally:
            req.password = None

    async def _pair_job(self, device_id: str, token: str) -> None:
        try:
            host = await pair_only(device_id, token, self._progress, self.find_timeout, self.client_factory)
            self.result = {"device_id": device_id, "host": host, "paired": host is not None}
            self.state = "done" if host else "failed"
            self.error = "" if host else "the panel did not answer on the network"
        except Exception as e:
            logger.exception("Pairing failed")
            self.state, self.error = "failed", f"unexpected error: {e}"
