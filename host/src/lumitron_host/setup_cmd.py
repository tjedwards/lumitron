"""``lumitron setup``: set up a panel over USB (Wi-Fi, timezone, LAN token) and pair this PC with it.

    lumitron setup                      # interactive: pick the port and network, type the Wi-Fi password
    lumitron setup --ssid Home          # password asked with a hidden prompt (never an argument)
    lumitron setup --keep-wifi          # only timezone + token + pairing
    lumitron setup --pair-only          # no USB: find the already set-up panel on the LAN and check the token
    lumitron setup --list-ports
    lumitron setup --install --profile 21x32 --power box-a   # a blank board: erase it, install Lumitron, set up
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from typing import Any

from . import panel_setup as ps
from . import panel_usb


def _tz(value: str) -> float:
    try:
        h = float(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError("an offset in hours, e.g. -6 or 5.5") from e
    why = ps.check_tz(h, False)
    if why:
        raise argparse.ArgumentTypeError(why)
    return h


def add_parser(sub: Any) -> None:
    p = sub.add_parser("setup", help="Set up a panel over USB (Wi-Fi, timezone) and pair this PC with it")
    p.add_argument("--port", help="Serial port (/dev/ttyACM0, COM5); default: the one Lumitron board plugged in")
    p.add_argument("--list-ports", action="store_true", help="List USB serial ports and exit")
    p.add_argument("--ssid", help="Wi-Fi network name (the password is asked for, hidden)")
    p.add_argument("--keep-wifi", action="store_true", help="Leave the panel's Wi-Fi as it is")
    p.add_argument("--no-wifi-test", action="store_true", help="Save without first trying the network on the panel")
    p.add_argument("--tz-offset", type=_tz, help="Standard-time UTC offset in hours (default: this PC's)")
    dst = p.add_mutually_exclusive_group()
    dst.add_argument("--us-dst", dest="us_dst", action="store_true", default=None,
                     help="Follow US daylight saving rules")
    dst.add_argument("--no-us-dst", dest="us_dst", action="store_false", help="No daylight saving")
    p.add_argument("--pair-only", action="store_true", help="Only find the panel on the LAN and check the token")
    p.add_argument("--install", action="store_true",
                   help="A blank board (no Lumitron yet): erase it and install Lumitron without asking first")
    p.add_argument("--reset", action="store_true",
                   help="Full reset: wipe the panel and install the latest signed Lumitron firmware")
    p.add_argument("--yes", action="store_true",
                   help="Skip confirmation prompts for --reset / --install")
    p.add_argument("--profile", choices=ps.PROFILES, help="Panel size (default for a new board: 21x32)")
    p.add_argument("--power", choices=[h["id"] for h in ps.HARDWARE_PRESETS],
                   help="How the panel is powered (default for a new board: box-a, Molex + USB with sense on GP4)")
    p.add_argument("--channel", choices=("stable", "beta"), default="stable",
                   help="Release channel to install on a new board (default: stable)")
    p.add_argument("--timeout", type=float, default=ps.FIND_TIMEOUT_S, help=argparse.SUPPRESS)


def _progress(step: str, state: str, detail: str) -> None:
    if state == "running":
        return
    mark = {"done": "ok  ", "skipped": "--  ", "failed": "FAIL"}.get(state, state)
    print(f"  {mark} {step:<8} {detail}", flush=True)


def _ask(prompt: str, default: str = "") -> str:
    try:
        v = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        v = ""
    return v or default


def _choose_port(args: argparse.Namespace) -> str | None:
    if args.port:
        return args.port
    ports = panel_usb.find_ports()
    one = panel_usb.pick_port(ports)
    if one is not None:
        print(f"Panel port: {one.device} ({one.description})")
        return one.device
    if not ports:
        print("No USB serial port found. Plug the panel into this PC with a USB data cable "
              "(some cables only carry power) and try again.", file=sys.stderr)
        return None
    for i, p in enumerate(ports, 1):
        print(f"  {i}. {p.device}  {p.description}{'  (Lumitron/ESP32)' if p.espressif else ''}")
    pick = _ask("Which port")
    if pick.isdigit() and 1 <= int(pick) <= len(ports):
        return ports[int(pick) - 1].device
    return pick or None


def _preset_label(preset_id: str) -> str:
    return next(h["label"] for h in ps.HARDWARE_PRESETS if h["id"] == preset_id)


def _new_board_hardware(args: argparse.Namespace, current_profile: str | None = None) -> dict[str, Any]:
    """--profile / --power as a checked hardware request (defaults: 21x32, box-a)."""
    preset = next(h for h in ps.HARDWARE_PRESETS if h["id"] == (args.power or "box-a"))
    hw, why = ps.check_hardware({"profile": args.profile or current_profile or "21x32", "power": preset["power"]})
    if hw is None:  # the presets are valid for every profile; a guard, not a user path
        raise SystemExit(f"Error: {why}")
    return hw


def _fmt_tz(tz: tuple[float, bool]) -> str:
    h = tz[0]
    sign = "+" if h >= 0 else "-"
    hh, mm = int(abs(h)), int(round((abs(h) % 1) * 60))
    return f"UTC{sign}{hh}{f':{mm:02d}' if mm else ''}{' with US daylight saving' if tz[1] else ''}"


def _pick_network(nets: list[dict[str, Any]], current: str) -> tuple[str, bool]:
    """(ssid, secure)"""
    if nets:
        print("Networks the panel can see (2.4 GHz):")
        for i, n in enumerate(nets, 1):
            print(f"  {i:2}. {n['ssid']}  ({n['rssi']} dBm{'' if n['secure'] else ', open'})")
    while True:
        v = _ask("Network number or name", current)
        if v.isdigit() and nets and 1 <= int(v) <= len(nets):
            n = nets[int(v) - 1]
            return n["ssid"], bool(n["secure"])
        if v:
            known = next((n for n in nets if n["ssid"] == v), None)
            return v, bool(known["secure"]) if known else True


def run(cfg: Any, args: argparse.Namespace) -> int:
    from .lumitron_config import LUMITRON_CONFIG_PATH, ConfigUnreadable, load_lumitron_file

    if args.list_ports:
        ports = panel_usb.find_ports()
        for p in ports:
            print(f"{p.device}  {p.description}{'  (Lumitron/ESP32)' if p.espressif else ''}")
        if not ports:
            print("No USB serial ports.")
        return 0

    if args.pair_only:
        pc = load_lumitron_file().pc
        if not pc.device_id or not pc.token:
            print("This PC has no panel pairing yet: run `lumitron setup` with the panel on USB.", file=sys.stderr)
            return 1
        print(f"Looking for panel {pc.device_id} on the network...")
        host = asyncio.run(ps.pair_only(pc.device_id, pc.token, _progress, args.timeout))
        return 0 if host else 1

    port = _choose_port(args)
    if not port:
        return 1
    ssid: str | None = None
    password: str | None = None
    try:
        if args.keep_wifi:
            got = ps.probe(port, scan=False)
        else:
            print("Asking the panel what it sees (its lights pause for a moment)...")
            got = ps.probe(port, scan=args.ssid is None)
        info = got["board"]
    except panel_usb.PanelUsbError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    install = bool(info.get("blank"))
    reinstall = bool(getattr(args, "reset", False)) and not install
    confirm_skip = bool(args.install or getattr(args, "yes", False))
    hardware = None
    if install:
        hardware = _new_board_hardware(args)
        print(f"The board on {port} ({info.get('usb_id')}) has no Lumitron firmware yet.\n"
              f"Setup will download Lumitron ({args.channel}) and MicroPython, ERASE the board and install them, "
              f"as a {hardware['profile']} panel powered by: {_preset_label(args.power or 'box-a')}.")
        if args.keep_wifi:
            print("Error: a new board has no Wi-Fi to keep: leave out --keep-wifi", file=sys.stderr)
            return 1
        if not confirm_skip and _ask("Erase the board and install Lumitron? (yes/no)", "no").lower() not in ("y", "yes"):
            print("Nothing was changed.")
            return 1
    elif reinstall:
        cur_power = info.get("power") if isinstance(info.get("power"), dict) and not args.power else None
        if cur_power is not None:
            hardware, _ = ps.check_hardware({"profile": args.profile or info.get("profile") or "21x32",
                                             "power": cur_power})
        if hardware is None:
            hardware = _new_board_hardware(args, info.get("profile"))
        print(f"Panel {info.get('device_id')}: firmware {info.get('version')}, MicroPython {info.get('micropython')}\n"
              f"Full reset will download Lumitron ({args.channel}), WIPE all files and settings on the board, "
              f"and install a fresh copy ({hardware['profile']}).")
        if args.keep_wifi:
            print("Error: --reset wipes the panel so Wi-Fi cannot be kept: leave out --keep-wifi", file=sys.stderr)
            return 1
        if not confirm_skip and _ask("Wipe the panel and install the latest Lumitron firmware? (yes/no)", "no").lower() not in ("y", "yes"):
            print("Nothing was changed.")
            return 1
    else:
        wifi_label = (f"Wi-Fi {info['wifi_ssid']!r}" if info.get("wifi_ssid")
                      else f"{len(info['wifi_networks'])} known Wi-Fi networks" if info.get("wifi_networks")
                      else "no Wi-Fi yet")
        conn_label = f", connected ({info['wifi_ip']})" if info.get("wifi_connected") and info.get("wifi_ip") else (
            ", connected to Wi-Fi" if info.get("wifi_connected") else "")
        print(f"Panel {info.get('device_id')}: firmware {info.get('version')}, MicroPython {info.get('micropython')}, "
              f"{wifi_label}{conn_label}")
        if not info.get("supports_setup"):
            print("This panel's firmware predates USB setup: let it update first, or run `lumitron setup --reset` "
                  "to install the latest firmware.", file=sys.stderr)
            return 1
        if args.profile or args.power:
            hardware = _new_board_hardware(args, info.get("profile"))
    keep_wifi = bool(args.keep_wifi)
    has_wifi = bool(info.get("wifi_ssid") or info.get("wifi_networks"))
    if not keep_wifi and not install and not reinstall and args.ssid is None and has_wifi and sys.stdin.isatty():
        if _ask("Keep the panel's existing Wi-Fi and just pair with this PC? (yes/no)", "yes").lower() in ("y", "yes"):
            keep_wifi = True
    if not keep_wifi:
        if args.ssid is not None:
            ssid, secure = args.ssid, True
        else:
            ssid, secure = _pick_network(got["networks"], str(info.get("wifi_ssid") or ""))
        password = getpass.getpass(f"Password for {ssid!r}{' (Enter for an open network)' if not secure else ''}: ")
        why = ps.check_wifi(ssid, password)
        if why:
            print(f"Error: {why}", file=sys.stderr)
            return 1
    tz_def = ps.default_tz()
    if isinstance(info.get("tz"), dict) and args.tz_offset is None and args.us_dst is None:
        off = info["tz"].get("offset_hours", tz_def[0])
        dst = info["tz"].get("us_dst", tz_def[1])
        if ps.check_tz(off, dst) is None:
            tz_def = (float(off), dst)
    tz = (args.tz_offset if args.tz_offset is not None else tz_def[0],
          args.us_dst if args.us_dst is not None else tz_def[1])
    if args.tz_offset is None and args.us_dst is None and sys.stdin.isatty():
        v = _ask(f"Timezone {_fmt_tz(tz)} -- Enter to keep, or an offset like -5 or 5.5")
        if v and v != _fmt_tz(tz):
            try:
                tz = (_tz(v), _ask("US daylight saving? (y/n)", "y" if tz[1] else "n").lower().startswith("y"))
            except argparse.ArgumentTypeError as e:
                print(f"Error: {e}", file=sys.stderr)
                return 1

    async def save(device_id: str, token: str) -> None:
        try:
            ps.save_pairing_file(LUMITRON_CONFIG_PATH, device_id, token)
        except ConfigUnreadable as e:
            raise ps.SetupError(f"{e}: fix lumitron.json by hand first") from e

    req = ps.SetupRequest(port, ssid, password, tz, test_wifi=not args.no_wifi_test, hardware=hardware,
                          install=install, channel=args.channel, reinstall=reinstall)
    print(f"Setting up the panel ({_fmt_tz(tz)}):")
    try:
        res = asyncio.run(ps.run_setup(req, _progress, save, find_timeout=args.timeout))
    except ps.SetupError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    finally:
        req.password = None
    print(res.message)
    return 0 if res.paired else 1
