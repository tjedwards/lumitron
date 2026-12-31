"""Command-line interface and systemd installer for the Lumitron PC companion."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import socket
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from . import ui
from .config import DEFAULT_CONFIG_PATH, AppConfig
from .daemon import LGC6Daemon
from . import oslayer
from .displays import available_backends, resolve_backend_name
from .migrate import config_stranded, migrate_install, migrate_user_dirs, stop_old_service
from .webos import (
    WebOSClient,
    WebOSError,
    normalize_app_id_to_input,
    wake_and_wait,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LINUX_ASSETS_DIR = Path(__file__).resolve().parent / "lumitron_assets" / "linux"
VENV_BIN = PROJECT_ROOT / ".venv" / "bin" / "lumitron"
LOCAL_BIN = Path.home() / ".local" / "bin" / "lumitron"
SERVICE_NAME = "lumitron.service"
LEGACY_SERVICE = "plasma-corner-dim-inhibit.service"
APPLICATIONS_DIR = Path.home() / ".local" / "share" / "applications"
LUMITRON_DESKTOP = "lumitron.desktop"


def _linux_asset(name: str) -> Path:
    """Bundled Linux install asset (works in wheel / `uv tool` installs and git checkouts)."""
    bundled = LINUX_ASSETS_DIR / name
    return bundled if bundled.is_file() else PROJECT_ROOT / name


def _resolve_lumitron_bin() -> Path:
    """The `lumitron` executable for the running environment (`uv tool`, venv, or git checkout)."""
    sibling = Path(sys.executable).parent / "lumitron"
    if sibling.is_file():
        return sibling
    return VENV_BIN


def _port_available(port: int) -> bool:
    """True when `127.0.0.1:<port>` is not currently bound by another listener."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _pick_free_http_port(preferred: int, max_tries: int = 100, is_free=_port_available) -> int:
    """Return `preferred` if free, else the next free port (e.g. 49153 when another user owns 49152)."""
    for offset in range(max_tries):
        port = preferred + offset
        if port > 65535:
            break
        if is_free(port):
            return port
    return preferred


def _install_local_bin(target: Path, dst: Path = LOCAL_BIN) -> str:
    """Ensure `~/.local/bin/lumitron` points to `target` without clobbering an identical link."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        if dst.exists() and target.exists() and dst.resolve() == target.resolve():
            return f"Keeping {dst} -> {target}"
    except OSError:
        pass
    if dst.is_symlink() or dst.exists():
        dst.unlink()
    dst.symlink_to(target)
    return f"Linked {dst} -> {target}"


def _ensure_install_config(cfg: AppConfig) -> None:
    """Create config.toml on a fresh install, shifting http_port if the default is already bound."""
    if cfg.config_path.exists():
        print(f"Keeping existing config: {cfg.config_path}")
        return
    port = getattr(getattr(cfg, "corner", None), "http_port", None)
    if isinstance(port, int) and not isinstance(port, bool):
        chosen = _pick_free_http_port(port)
        if chosen != port:
            print(f"Port 127.0.0.1:{port} is already in use; using http_port = {chosen}.")
            cfg.corner.http_port = chosen
    cfg.save()
    print(f"Created config: {cfg.config_path}")


ICONS_DIR = Path.home() / ".local" / "share" / "icons" / "hicolor"


def _install_icons(brand_dir: Path, icons_dir: Path) -> list[Path]:
    """Put the Lumitron logo in the user's hicolor icon theme (``Icon=lumitron`` in the launchers)."""
    import shutil

    done = []
    for src in sorted(brand_dir.glob("lumitron-*.png")):
        size = src.stem.split("-", 1)[1]
        if not size.isdigit():
            continue
        dst = icons_dir / f"{size}x{size}" / "apps" / "lumitron.png"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        done.append(dst)
    svg = brand_dir / "lumitron.svg"
    if svg.exists():
        dst = icons_dir / "scalable" / "apps" / "lumitron.svg"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(svg, dst)
        done.append(dst)
    if done:  # KDE / GTK pick up new theme files only after the cache timestamp moves
        try:
            icons_dir.touch()
        except OSError:
            pass
    return done


def _install_desktop_entry(src: Path, dst_dir: Path, exe: Path) -> Path:
    """Install the Lumitron launcher with an absolute Exec path (desktop entries do not
    expand ~ or $HOME, and ~/.local/bin is not always on the session PATH)."""
    lines = []
    for line in src.read_text(encoding="utf-8").splitlines():
        if line.startswith("Exec=lumitron "):
            line = f"Exec={exe} " + line[len("Exec=lumitron "):]
        lines.append(line)
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    dst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dst


def _tv_disabled_by_backend(cfg: AppConfig) -> bool:
    """[display] backend selects something other than the TV: say so (auto + empty ip keeps the old path)."""
    if resolve_backend_name(cfg) == "lg_webos":
        return False
    requested = (cfg.display.backend or "").strip().lower()
    if not cfg.tv.configured and requested not in available_backends():  # auto (or unknown -> auto)
        return False
    print(f"TV control is off: [display] backend = {cfg.display.backend!r} in {cfg.config_path}.")
    return True


async def _run_pair(cfg: AppConfig) -> int:
    if _tv_disabled_by_backend(cfg):
        return 2
    if not cfg.tv.configured:
        print(f"No TV configured: set [tv] ip and mac in {cfg.config_path}, then run `lumitron pair` again.")
        return 2
    print(f"Connecting to LG C6 at {cfg.tv.ip} (MAC {cfg.tv.mac})...")
    print("If a prompt appears on your TV screen, click Accept with the LG remote.")
    tv = WebOSClient(cfg.tv, cfg.client_key_path)
    try:
        await tv.connect(allow_pairing=True, pairing_timeout_s=60.0)
        print(f"Paired! Client key saved to {cfg.client_key_path}")

        try:
            info = await tv.get_system_info()
            model = info.get("modelName", "LG TV")
            print(f"TV Model: {model}")
        except Exception:
            pass

        try:
            fg = await tv.get_foreground_app()
            app_id = str(fg.get("appId", ""))
            print(f"Current foreground app/input: {app_id}")
            if app_id.lower().startswith("com.webos.app.hdmi"):
                hdmi = normalize_app_id_to_input(app_id)
                if cfg.tv.pc_input != hdmi:
                    cfg.tv.pc_input = hdmi
                    cfg.save()
                    print(f"Auto-configured pc_input = {hdmi!r} in {cfg.config_path}")
        except Exception as e:
            print(f"Note: could not detect current HDMI input: {e}")

        try:
            await tv.toast(f"LG C6 paired with {socket.gethostname()}!")
        except Exception:
            pass
    finally:
        await tv.close()
    return 0


def _run_phone(cfg: AppConfig, use_ip: bool = False, show_qr: bool = True) -> int:
    from .lumitron_config import LUMITRON_CONFIG_PATH, load_lumitron_file
    from .lumitron_state import STATE_PATH, load_state_cache, panel_mdns_hostname
    from .qrcode_svg import qr_ascii

    data: dict | None = None
    url = f"http://127.0.0.1:{cfg.corner.http_port}/lumitron/phone-qr"
    try:
        req = urllib.request.Request(url, headers={"X-Lumitron": "cli"})
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        # Daemon offline: compute directly from local config + state cache
        lf = load_lumitron_file(LUMITRON_CONFIG_PATH)
        cache = load_state_cache(STATE_PATH)
        host_name = panel_mdns_hostname(lf.pc.device_id)
        ip = cache.get("last_host") or lf.pc.fixed_host
        tok = lf.pc.token or ""
        frag = f"#t={tok}" if tok else ""
        mdns_disp = f"http://{host_name}/" if host_name else None
        ip_disp = f"http://{ip}/" if ip else None
        data = {
            "ok": bool(mdns_disp or ip_disp),
            "hostname": host_name,
            "ip": ip,
            "has_token": bool(tok),
            "display_url": mdns_disp or ip_disp,
            "display_ip_url": ip_disp,
            "url": (mdns_disp + frag) if mdns_disp else ((ip_disp + frag) if ip_disp else None),
            "ip_url": (ip_disp + frag) if ip_disp else None,
        }

    target = (data.get("ip_url") if use_ip else data.get("url")) or data.get("url") or data.get("ip_url")
    display = (data.get("display_ip_url") if use_ip else data.get("display_url")) or data.get("display_url") or data.get("display_ip_url")
    if not target:
        print("No panel address known yet (pair the panel or wait for LAN discovery).", file=sys.stderr)
        return 1
    print(f"Phone remote: {display}")
    if data.get("display_ip_url") and data.get("display_ip_url") != display:
        print(f"IP fallback:  {data['display_ip_url']}")
    if data.get("has_token"):
        print("Auth:         QR includes your LAN token (direct URL prompts for a 4-digit panel PIN)")
    if show_qr:
        print()
        print(qr_ascii(target))
    return 0


def _run_presence(cfg: AppConfig, as_json: bool = False) -> int:
    url = f"http://127.0.0.1:{cfg.corner.http_port}/status"
    try:
        with urllib.request.urlopen(url, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"Daemon not reachable: {e}", file=sys.stderr)
        return 2

    out = {
        "presence": data.get("presence", "unknown"),
        "present": bool(data.get("present", False)),
        "away_seconds": int(data.get("away_seconds", 0)),
        "parked_seconds": int(data.get("parked_seconds", 0)),
        "corner_parked": bool(data.get("corner_parked", False)),
        "screen_locked": bool(data.get("screen_locked", False)),
    }
    if as_json:
        print(json.dumps(out))
    else:
        suffix = f" ({out['away_seconds']}s)" if not out["present"] and out["away_seconds"] > 0 else ""
        print(f"{out['presence']}{suffix}")
    return 0 if out["present"] else 1


def _run_alert(cfg: AppConfig, message: str, wake: bool = False) -> int:
    qs = urllib.parse.urlencode({"message": message, "wake": "1" if wake else "0"})
    url = f"http://127.0.0.1:{cfg.corner.http_port}/alert?{qs}"
    try:
        req = urllib.request.Request(url, headers={"X-Lumitron": "cli"})
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        print(f"Alert sent ({', '.join(data.get('channels', []))}; presence={data.get('presence')})")
        return 0
    except Exception as e:
        print(f"Failed sending alert via daemon: {e}", file=sys.stderr)
        return 1


def _run_screen(cfg: AppConfig, action: str | None = None, value: str | None = None) -> int:
    base = f"http://127.0.0.1:{cfg.corner.http_port}/screen"
    try:
        if action == "contrast" and value is not None:
            v = value.strip()
            body = {"action": "contrast"}
            if v.startswith(("+", "-")):
                body["delta"] = int(v)
            else:
                body["value"] = int(v)
            req = urllib.request.Request(
                base,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Lumitron": "cli"},
                method="POST",
            )
        elif action in ("toggle", "select", "reselect", "stop"):
            payload = json.dumps({"action": action}).encode("utf-8")
            req = urllib.request.Request(
                base, data=payload, headers={"Content-Type": "application/json", "X-Lumitron": "cli"}, method="POST"
            )
        else:
            req = urllib.request.Request(base, method="GET")
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        panel = data.get("panel") or {}
        peers = [f"{p.get('ip')} {p.get('cols')}x{p.get('rows')}{'' if p.get('alive') else ' (quiet)'}" for p in data.get("peers") or []]
        stats = data.get("stats") or {}
        line = (
            f"Screen mirror: {data.get('state')}{' (paused)' if data.get('paused') else ''} | "
            f"capture={data.get('capture')} | sampler={data.get('sampler')} | contrast={data.get('contrast', 0):+d} | "
            f"panel={panel.get('cols')}x{panel.get('rows')}"
        )
        if stats.get("kbps"):
            line += f" | {stats.get('fps')} fps, {stats.get('kbps')} kbit/s"
        print(line)
        if peers:
            print("Panels:  " + ", ".join(peers))
        if data.get("error"):
            print(f"Error:   {data['error']}")
        return 0
    except Exception as e:
        print(f"Failed querying/controlling screen mirror via daemon: {e}", file=sys.stderr)
        return 1


def _daemon_lumitron(cfg: AppConfig, action: str | None = None) -> dict | None:
    """The running daemon's Lumitron view (None if the daemon is not reachable)."""
    res = _daemon_lumitron_call(
        cfg, "POST" if action else "GET", "/lumitron", {"action": action} if action else None, timeout=2.0
    )
    return res[1] if res is not None and res[0] == 200 and isinstance(res[1], dict) else None


def _duration(text: str) -> float:
    """argparse type for --for: seconds ("90"), or with units ("15m", "1h", "1h30m", "45s")."""
    import re

    t = text.strip().lower()
    try:
        v = float(t)
    except ValueError:
        parts = re.fullmatch(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?(?:(\d+(?:\.\d+)?)s)?", t)
        if not t or parts is None or not any(parts.groups()):
            raise argparse.ArgumentTypeError(f"bad duration {text!r} (use 90, 15m, 1h, 1h30m)") from None
        h, m, s = (float(g) if g else 0.0 for g in parts.groups())
        v = h * 3600 + m * 60 + s
    if not v == v or v in (float("inf"), float("-inf")):
        raise argparse.ArgumentTypeError(f"bad duration {text!r}")
    if v <= 0:
        raise argparse.ArgumentTypeError("the duration must be > 0")
    return v


def _fmt_duration(s: float | None) -> str:
    if s is None:
        return "until cleared"
    s = int(round(s))
    if s >= 3600:
        return f"{s // 3600}h{(s % 3600) // 60:02d}m" if s % 3600 else f"{s // 3600}h"
    if s >= 60:
        return f"{s // 60}m{s % 60:02d}s" if s % 60 else f"{s // 60}m"
    return f"{s}s"


def _daemon_lumitron_call(
    cfg: AppConfig, method: str, path: str, payload: dict | None = None, timeout: float = 8.0
) -> tuple[int, dict] | None:
    """One /lumitron/* call to the running daemon: (HTTP status, JSON body), or None if it is not reachable."""
    import urllib.error

    url = f"http://127.0.0.1:{cfg.corner.http_port}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json", "X-Lumitron": "cli"}, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except ValueError:
            return e.code, {"error": str(e)}
    except Exception:
        return None


def _lumitron_ui_direct(cfg: AppConfig | None = None) -> int:
    """Open the Lumitron Manager without the daemon (same transient unit the daemon would use)."""
    from .config import CornerConfig
    from .daemon import LUMITRON_UI_QML, LUMITRON_UI_UNIT

    if not LUMITRON_UI_QML.exists():
        print(f"The Lumitron Manager window is not installed yet ({LUMITRON_UI_QML}).", file=sys.stderr)
        return 1
    port = cfg.corner.http_port if cfg is not None else CornerConfig.http_port
    api_args = ["--api", f"http://127.0.0.1:{port}"]
    if oslayer.current().name != "linux":  # no systemd: a detached window process (pythonw / Lumitron.exe)
        try:
            subprocess.Popen(ui.qml_argv("manager", api_args), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True, **ui.spawn_kwargs())
        except OSError as e:
            print(f"Could not start the Lumitron Manager: {e}", file=sys.stderr)
            return 1
        return 0
    if subprocess.run(["systemctl", "--user", "is-active", "--quiet", LUMITRON_UI_UNIT]).returncode == 0:
        print("The Lumitron Manager is already open (the daemon is not running, so it cannot be raised).")
        return 0
    r = subprocess.run(ui.systemd_unit_argv(LUMITRON_UI_UNIT, "manager", api_args))
    return 0 if r.returncode == 0 else 1


def _run_lumitron_via_daemon(cfg: AppConfig, args: argparse.Namespace, cmd: str) -> int | None:
    """play / dim / ui through the daemon (persisted selection, manual dim). None: not reachable."""
    if cmd == "play":
        res = _daemon_lumitron_call(cfg, "POST", "/lumitron/select", {"scene": args.scene})
        done = f"Selected {args.scene} (saved in lumitron.json and pushed to the panel)."
    elif cmd == "dim":
        if args.level == "auto":
            res = _daemon_lumitron_call(cfg, "DELETE", "/lumitron/dim", {})
            done = "Manual dim released."
        else:
            try:
                pct = float(args.level.rstrip("%"))
                if pct != pct or pct in (float("inf"), float("-inf")):
                    raise ValueError
            except ValueError:
                print(f"Bad dim level {args.level!r} (0..100 or auto)", file=sys.stderr)
                return 2
            level = max(0.0, min(1.0, pct / 100.0))
            res = _daemon_lumitron_call(cfg, "POST", "/lumitron/dim", {"level": level, "for_s": args.for_s})
            done = f"Manual dim {round(level * 100)}% ({_fmt_duration(args.for_s)}); `lumitron lumitron dim auto` releases it."
    elif cmd == "ui":
        file_arg = getattr(args, "file", None)
        if file_arg:
            from . import image_cmd

            return image_cmd.open_file(cfg, file_arg, notify=True)
        allow = getattr(oslayer.current(), "allow_foreground", None)
        if allow is not None:
            allow()
        res = _daemon_lumitron_call(cfg, "POST", "/lumitron/ui", {})
        done = ""
    else:
        return None
    if res is None:
        return None
    code, data = res
    if code != 200:
        print(f"Daemon refused ({code}): {data.get('error') or data}", file=sys.stderr)
        return 1
    if cmd == "dim" and getattr(args, "fade", None) is not None:
        print("Warning: --fade is ignored via the daemon (uses pc.dim_fade_ms).", file=sys.stderr)
    if cmd == "ui":
        done = {"spawned": "Opened the Lumitron Manager.", "activated": "Raised the Lumitron Manager."}.get(
            str(data.get("action")), "The Lumitron Manager is already open.")
    print(done)
    return 0


async def _lumitron_host(cfg: AppConfig, client, pc, daemon_view: dict | None) -> str | None:
    from .lumitron import load_state_cache
    from .discovery import is_broadcast_or_auto, neighbour_ips

    if pc.host and not is_broadcast_or_auto(pc.host):
        return pc.host
    if daemon_view and daemon_view.get("host") and (
        not pc.device_id or daemon_view.get("device_id") == pc.device_id
    ):
        return str(daemon_view["host"])

    def pick(found: dict) -> str | None:
        from .lumitron_client import SUPPORTED_PROTOS

        for ip, pong in sorted(found.items()):
            if pc.device_id and pong.device_id != pc.device_id:
                continue
            if pong.proto not in SUPPORTED_PROTOS:
                print(f"Lumitron at {ip} speaks protocol {pong.proto} (want one of {SUPPORTED_PROTOS}); "
                      "skipping it. Update the host.", file=sys.stderr)
                continue
            return ip
        return None

    last = load_state_cache().get("last_host")
    cands = ([last] if isinstance(last, str) else []) + neighbour_ips()
    host = pick(await client.discover(cands, sweep=False, wait_s=0.6))
    if host is None:
        print("Searching the local /24 for a Lumitron coordinator...", file=sys.stderr)
        host = pick(await client.discover(cands, sweep=True, wait_s=1.5))
    return host


async def _run_lumitron(cfg: AppConfig, args: argparse.Namespace) -> int:
    from .lumitron import LumitronClient, LumitronError, load_lumitron_file, load_state_cache, migrate_legacy_files

    migrate_legacy_files()
    cmd = args.lumitron_cmd or "status"
    bf = load_lumitron_file()
    if bf.error:
        print(f"Warning: {bf.error}", file=sys.stderr)
    pc = bf.pc

    view = _daemon_lumitron(cfg)
    if cmd in ("play", "dim", "ui"):
        if cmd == "ui" and getattr(args, "file", None):
            from . import image_cmd

            return image_cmd.open_file(cfg, args.file, notify=True)
        via = view is not None and (view.get("enabled") or cmd == "ui") and not (cmd == "play" and args.for_s)
        rc = _run_lumitron_via_daemon(cfg, args, cmd) if via else None
        if rc is not None:
            return rc
        if cmd == "ui":
            return _lumitron_ui_direct(cfg)
    if cmd == "config":
        if bf.panel_body is None:
            print(f"Nothing to push ({bf.error or 'lumitron.json is missing or has only a \"pc\" section'}).")
            return 1
        if view is not None and view.get("enabled"):
            view = _daemon_lumitron(cfg, "push") or view
            print(f"Asked the daemon to push lumitron.json to {view.get('host') or 'the panel (once found)'}.")
            return 0
    async with LumitronClient(pc.token) as client:
        if cmd == "discover":
            from .discovery import neighbour_ips

            last = load_state_cache().get("last_host")
            cands = ([last] if isinstance(last, str) else []) + neighbour_ips()
            found = await client.discover(cands, sweep=True)
            for ip, p in sorted(found.items()):
                print(f"{ip}  {p.device_id}  {p.cols}x{p.rows}  boot={p.boot_id}  proto={p.proto}")
            if not found:
                print("No Lumitron coordinator answered on UDP 5007.")
            return 0 if found else 1

        host = await _lumitron_host(cfg, client, pc, view)
        if host is None:
            print("No Lumitron coordinator found (set \"pc\": {\"host\": ...} in lumitron.json).", file=sys.stderr)
            return 1

        try:
            if cmd == "config":
                r = await client.push_config(host, bf.panel_body)
            elif cmd == "status":
                r = await client.request(host, "state")
                if r.get("ok"):
                    ov = json.dumps(r.get("overlays"))
                    print(f"Lumitron {r.get('device_id')} at {host}: scene={r.get('scene')} dim={r.get('dim')} "
                          f"rail={r.get('rail')} ({r.get('est_ma')}/{r.get('budget_ma')} mA) "
                          f"time_valid={r.get('time_valid')} uptime={r.get('uptime_s')}s")
                    names = r.get("scenes")
                    if not isinstance(names, list):  # left out of a state reply too big for one datagram
                        try:
                            cat = await client.scenes(host)
                            names = [s.get("name") for s in cat.get("scenes") or [] if isinstance(s, dict)]
                        except (LumitronError, OSError, asyncio.TimeoutError, ValueError):
                            names = []
                    print(f"Selection: {(r['selection'].get('scene') if isinstance(r.get('selection'), dict) else r.get('selection')) or '-'}   Scenes: {', '.join(str(n) for n in names)}")
                    print(f"Overlays: {ov or '-'}   Config hash: {r.get('config_hash')}   Presence: {r.get('presence')}")
                    if view is not None:
                        print(f"Daemon: leases={view.get('leases')} intent={view.get('intent')}"
                              f"{'  error=' + view['error'] if view.get('error') else ''}")
                        if view.get("why"):
                            print(f"Why:     {view['why']}")
                        for k, m in (view.get("manual") or {}).items():
                            print(f"Manual:  {k} {round(m['level'] * 100)}% ({_fmt_duration(m.get('remaining_s'))})")
                    else:
                        print("Daemon: not reachable (leases only run inside `lumitron daemon`)")
                    return 0
            elif cmd == "play":
                kw = {"scene": args.scene}
                if args.for_s is not None:
                    kw["for_s"] = args.for_s
                r = await client.request(host, "play", **kw)
            elif cmd == "dim":
                if args.level == "auto":
                    level = None
                else:
                    pct = float(args.level.rstrip("%"))
                    level = max(0.0, min(1.0, pct / 100.0))
                fade_ms = 800 if getattr(args, "fade", None) is None else args.fade
                kw = {"level": level, "fade_ms": fade_ms}
                if args.for_s is not None:
                    kw["for_s"] = args.for_s
                r = await client.request(host, "dim", **kw)
            elif cmd == "overlay":
                kw = {"name": args.name, "show": args.state == "show"}
                if args.for_s is not None:
                    kw["for_s"] = args.for_s
                r = await client.request(host, "overlay", **kw)
            elif cmd == "event":
                kw = {"name": args.name}
                if getattr(args, "value", None) is not None:
                    kw["value"] = args.value
                r = await client.request(host, "event", **kw)
            else:
                print(f"Unknown lumitron command {cmd!r}", file=sys.stderr)
                return 2
        except (LumitronError, OSError, TimeoutError, ValueError) as e:
            print(f"Lumitron at {host}: {e}", file=sys.stderr)
            return 1

    if r.get("ok"):
        extra = {k: v for k, v in r.items() if k not in ("ok", "id", "v")}
        print(f"OK {json.dumps(extra)}" if extra else "OK")
        return 0
    print(f"Refused: {r.get('error')}", file=sys.stderr)
    return 1


def _run_mouse(cfg: AppConfig, action: str | None = None) -> int:
    base = f"http://127.0.0.1:{cfg.corner.http_port}/mouse"
    try:
        if action in ("on", "off"):
            payload = json.dumps({"enabled": action == "on"}).encode("utf-8")
            req = urllib.request.Request(
                base, data=payload, headers={"Content-Type": "application/json", "X-Lumitron": "cli"}, method="POST"
            )
        elif action == "toggle":
            req = urllib.request.Request(
                base, data=b"{}", headers={"Content-Type": "application/json", "X-Lumitron": "cli"}, method="POST"
            )
        else:
            req = urllib.request.Request(base, method="GET")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        state = "on" if data.get("enabled") else "off"
        peers = data.get("peers") or []
        peer_str = f", peers={peers}" if peers else ""
        extra = (
            f" ({data['error']})"
            if data.get("error")
            else f" (devices={data.get('device_count')}, {data.get('target_host')}:{data.get('udp_port')} @{data.get('hz')}Hz{peer_str})"
        )
        print(f"Mouse UDP tracking: {state}{extra}")
        return 0
    except Exception as e:
        print(f"Failed querying/toggling mouse tracking via daemon: {e}", file=sys.stderr)
        return 1


async def _run_status(cfg: AppConfig) -> int:
    print(f"Config:   {cfg.config_path}")
    print(f"TV:       {cfg.tv.ip} (MAC {cfg.tv.mac}, pc_input={cfg.tv.pc_input or 'any'})")

    # Query local daemon if running
    try:
        url = f"http://127.0.0.1:{cfg.corner.http_port}/status"
        with urllib.request.urlopen(url, timeout=1.0) as resp:
            dstat = json.loads(resp.read().decode("utf-8"))
        print(
            f"Daemon:   running (corner_parked={dstat['corner_parked']}, "
            f"dimmed={dstat['dimmed']}, locked={dstat['screen_locked']}, "
            f"panel_off={dstat['panel_off_by_daemon']})"
        )
        mstat = dstat.get("mouse")
        if isinstance(mstat, dict):
            m_err = f", error={mstat['error']}" if mstat.get("error") else ""
            peers = mstat.get("peers") or []
            p_str = f", peers={peers}" if peers else ""
            print(
                f"Mouse:    {'on' if mstat.get('enabled') else 'off'} "
                f"(active={mstat.get('active')}, devices={mstat.get('device_count')}, "
                f"target={mstat.get('target_host')}:{mstat.get('udp_port')} @{mstat.get('hz')}Hz{p_str}{m_err})"
            )
    except Exception:
        print("Daemon:   not reachable on local status port")

    if _tv_disabled_by_backend(cfg):
        return 0
    try:
        async with WebOSClient(cfg.tv, cfg.client_key_path) as tv:
            power = await tv.get_power_state()
            fg = await tv.get_foreground_app()
            vol = await tv.get_volume()
            print(f"Power:    {power.get('state', power)}")
            print(f"Input:    {fg.get('appId', fg)}")
            output_str = f", output={vol['soundOutput']}" if vol.get("soundOutput") else ""
            print(f"Volume:   {vol.get('volume', '?')} (muted={vol.get('muted', '?')}{output_str})")
    except WebOSError as e:
        print(f"TV State: unreachable / error ({e})")
        return 1
    return 0


async def _run_tv_action(cfg: AppConfig, args: argparse.Namespace) -> int:
    cmd = args.command
    if _tv_disabled_by_backend(cfg):
        return 2

    if cmd == "wake":
        ok = await wake_and_wait(
            cfg.tv,
            cfg.client_key_path,
            switch_input=not args.no_switch,
            max_wait_s=args.timeout,
        )
        return 0 if ok else 1

    async with WebOSClient(cfg.tv, cfg.client_key_path) as tv:
        if cmd == "off":
            if cfg.power.input_aware and not args.force:
                matches, current = await tv.is_pc_input_active()
                if not matches:
                    print(f"Skipped power off: TV is on {current!r} (use --force to override).")
                    return 0
            await tv.power_off()
            print("LG C6 powered off to standby.")
        elif cmd == "screen-off":
            await tv.turn_screen_off()
            print("LG C6 panel turned off (HDMI link active).")
        elif cmd == "screen-on":
            await tv.turn_screen_on()
            print("LG C6 panel turned on.")
        elif cmd == "screen-toggle":
            state = await tv.get_power_state()
            if state.get("state") == "Screen Off":
                await tv.turn_screen_on()
                print("LG C6 panel turned on.")
            else:
                await tv.turn_screen_off()
                print("LG C6 panel turned off.")
        elif cmd == "inputs":
            devices = await tv.get_inputs()
            for dev in devices:
                conn = "connected" if dev.get("connected") else "disconnected"
                print(f"{dev.get('id'):<10} {dev.get('label', ''):<24} ({conn})")
        elif cmd == "input":
            target = args.input_id or cfg.tv.pc_input
            if not target:
                print("No input specified and pc_input is not set in config.", file=sys.stderr)
                return 2
            await tv.switch_input(target)
            print(f"Switched TV input to {normalize_app_id_to_input(target)}.")
        elif cmd == "volume":
            val = args.level
            if val is None:
                v = await tv.get_volume()
                print(f"Volume: {v.get('volume')} (muted={v.get('muted')})")
            elif val == "mute":
                await tv.set_mute(True)
                print("TV muted.")
            elif val == "unmute":
                await tv.set_mute(False)
                print("TV unmuted.")
            elif val.startswith(("+", "-")):
                cur = int((await tv.get_volume()).get("volume", 0))
                new_vol = max(0, min(100, cur + int(val)))
                await tv.set_volume(new_vol)
                print(f"Volume: {new_vol}")
            else:
                new_vol = max(0, min(100, int(val)))
                await tv.set_volume(new_vol)
                print(f"Volume: {new_vol}")
        elif cmd == "toast":
            msg = " ".join(args.message)
            await tv.toast(msg)
            print(f"Sent toast: {msg}")
    return 0


async def _run_test_corner(cfg: AppConfig) -> int:
    print("=== Running 3-second corner dim & inhibit self-test ===")
    layer = oslayer.current()
    dm = layer.display_dimmer(cfg.corner.dim_percent)
    inh = layer.keep_awake(cfg.corner)  # not started: it connects (and closes) its own buses
    try:
        print("1. Activating sleep/screensaver/logind inhibition...")
        await inh.inhibit()
        print(f"2. Dimming display to {cfg.corner.dim_percent}%...")
        await dm.dim()
        await asyncio.sleep(3.0)
        print("3. Restoring display and releasing inhibition...")
        await dm.restore()
        await inh.close()
        print("=== Self-test complete ===")
        return 0
    finally:
        await dm.restore()
        await inh.close()


def _run_install_windows(cfg: AppConfig, layer: oslayer.OsLayer, start_now: bool) -> int:
    """Source installs on Windows (the packaged app uses its installer): config + start at login."""
    _ensure_install_config(cfg)
    try:
        print(layer.autostart().enable(start_now=start_now))
    except OSError as e:
        print(f"Could not set up start at login: {e}", file=sys.stderr)
        return 1
    return 0


def _run_install(cfg: AppConfig, start_now: bool = True) -> int:
    layer = oslayer.current()
    if layer.name == "windows":
        return _run_install_windows(cfg, layer, start_now)
    if layer.name != "linux":
        print(f"`lumitron install` is not supported on {layer.name}.", file=sys.stderr)
        return 1
    autostart = layer.autostart(_linux_asset(SERVICE_NAME))

    # 0. Remove what the pre-rename `lg-c6 install` set up (unit, link, launcher, KWin script)
    for line in migrate_install():
        print(f"Migrated from lg-c6: {line}")

    # 1. Ensure config exists (auto-pick a free http_port on fresh install if 49152 is already taken)
    _ensure_install_config(cfg)

    # 2. Install ~/.local/bin/lumitron symlink
    print(_install_local_bin(_resolve_lumitron_bin(), LOCAL_BIN))

    # 3. Install systemd user service
    unit_dst = autostart.install_unit()  # Linux-only step (SystemdUserAutostart); enable() reloads + enables
    print(f"Installed systemd unit: {unit_dst}")

    # 3a. The logo in the hicolor icon theme (launchers say Icon=lumitron)
    icons = _install_icons(Path(__file__).resolve().parent / "lumitron_assets" / "brand", ICONS_DIR)
    print(f"Installed {len(icons)} icon files under {ICONS_DIR}")

    # 3b. Lumitron Manager launcher (app menu entry; bind a KDE global shortcut to it)
    desktop_src = _linux_asset(LUMITRON_DESKTOP)
    if desktop_src.exists():
        desktop_dst = _install_desktop_entry(desktop_src, APPLICATIONS_DIR, LOCAL_BIN)
        print(f"Installed launcher: {desktop_dst}")
    else:
        print(f"Skipping the Lumitron launcher ({desktop_src} not found)")

    from .share_cmd import register_handler

    print(register_handler(APPLICATIONS_DIR, LOCAL_BIN))  # lumitron:// share links

    old_desktop = APPLICATIONS_DIR / "lg-c6-buddy.desktop"  # pre-Lumitron launcher
    if old_desktop.exists() or old_desktop.is_symlink():
        old_desktop.unlink()
        print(f"Removed the old launcher: {old_desktop}")

    # 4. Stop/disable legacy corner daemon if present so ports & KWin script don't collide
    res = subprocess.run(
        ["systemctl", "--user", "is-enabled", LEGACY_SERVICE],
        capture_output=True,
        text=True,
    )
    active = subprocess.run(
        ["systemctl", "--user", "is-active", LEGACY_SERVICE],
        capture_output=True,
        text=True,
    )
    if res.returncode == 0 or active.returncode == 0:
        print(f"Stopping & disabling legacy {LEGACY_SERVICE} (now integrated into {SERVICE_NAME})...")
        subprocess.run(["systemctl", "--user", "disable", "--now", LEGACY_SERVICE], check=False)

    was_active = subprocess.run(
        ["systemctl", "--user", "is-active", "--quiet", SERVICE_NAME],
        capture_output=True,
    ).returncode == 0
    print(autostart.enable(start_now))
    if start_now and was_active:
        subprocess.run(["systemctl", "--user", "restart", SERVICE_NAME], check=True)
        print(f"Restarted {SERVICE_NAME}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lumitron",
        description="Lumitron PC companion: LED panel control, desktop HUD, screen mirror and optional LG webOS TV control",
    )
    parser.add_argument("-c", "--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Path to config.toml")
    parser.add_argument("-d", "--debug", action="store_true", help="Enable verbose debug logging")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("pair", help="Pair with the LG C6 and auto-detect PC HDMI input")
    sub.add_parser("status", help="Show daemon and LG C6 TV status")

    p_wake = sub.add_parser("wake", help="Wake LG C6 via Wake-on-LAN")
    p_wake.add_argument("--no-switch", action="store_true", help="Do not switch to pc_input after waking")
    p_wake.add_argument("--timeout", type=float, default=15.0, help="Seconds to wait for TV to respond")

    p_off = sub.add_parser("off", help="Power off LG C6 into standby")
    p_off.add_argument("--force", action="store_true", help="Ignore input_aware check")

    sub.add_parser("screen-off", help="Turn off OLED panel (keeps HDMI link alive)")
    sub.add_parser("screen-on", help="Turn on OLED panel")
    sub.add_parser("screen-toggle", help="Toggle OLED panel screen on/off")
    sub.add_parser("inputs", help="List TV external inputs")

    p_in = sub.add_parser("input", help="Switch TV input (defaults to configured pc_input)")
    p_in.add_argument("input_id", nargs="?", help="Input ID, e.g. HDMI_1")

    p_vol = sub.add_parser("volume", help="Get/set TV volume (e.g. 20, +5, -5, mute, unmute)")
    p_vol.add_argument("level", nargs="?", help="Target volume, delta, mute, or unmute")

    p_toast = sub.add_parser("toast", help="Display a toast notification on the LG C6")
    p_toast.add_argument("message", nargs="+", help="Message text")

    p_pres = sub.add_parser("presence", help="Report user presence for agents/scripts (exit 0=present, 1=away)")
    p_pres.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    p_alert = sub.add_parser("alert", help="Smart notification: KDE desktop if present, + LG C6 toast if away")
    p_alert.add_argument("--wake", action="store_true", help="Also wake/undim screen if panel was blanked")
    p_alert.add_argument("message", nargs="+", help="Alert message text")

    p_mouse = sub.add_parser("mouse", help="Get or toggle Lumitron UDP mouse tracking")
    p_mouse.add_argument("action", nargs="?", choices=["on", "off", "toggle", "status"], help="Action (default: status)")

    p_screen = sub.add_parser("screen", help="Lumitron screen mirror (selector / live stream)")
    p_screen.add_argument(
        "action", nargs="?", choices=["toggle", "select", "reselect", "stop", "status", "contrast"],
        help="toggle (default for a hotkey), select, reselect (from last box), stop, status (default), contrast",
    )
    p_screen.add_argument("value", nargs="?", help="contrast: absolute step (-8..8) or relative (+1 / -1)")

    p_lumitron = sub.add_parser("lumitron", help="Lumitron panel coordinator (scenes, dim, overlays, config)")
    bsub = p_lumitron.add_subparsers(dest="lumitron_cmd")
    bsub.add_parser("status", help="Panel state and the daemon's leases (default)")
    bsub.add_parser("discover", help="Find coordinators on the LAN (unicast /24 sweep)")
    b_play = bsub.add_parser(
        "play", help="Select a scene (via the daemon: saved and pushed). Without the daemon: play it once on the panel"
    )
    b_play.add_argument("scene")
    b_play.add_argument("--for", dest="for_s", type=_duration, help="Play once as a lease of this length (90, 15m, 1h) straight on the panel, not saved")
    b_ui = bsub.add_parser("ui", help="Open (or raise) the Lumitron Manager window, or open a PNG on the panel")
    b_ui.add_argument("file", nargs="?", help="Optional .png image to show on the panel")
    b_dim = bsub.add_parser("dim", help="Manual dim in percent, or 'auto' to release it")
    b_dim.add_argument("level", help="0..100 (%%) or auto")
    b_dim.add_argument("--for", dest="for_s", type=_duration, help="How long: 90, 15m, 1h (default: until auto)")
    b_dim.add_argument("--fade", type=int, default=None, help="Fade in ms (default 800)")
    b_ov = bsub.add_parser("overlay", help="Show or hide an overlay (e.g. clock)")
    b_ov.add_argument("name")
    b_ov.add_argument("state", choices=["show", "hide"])
    b_ov.add_argument("--for", dest="for_s", type=_duration, help="Lease length (90, 15m, 1h)")
    b_ev = bsub.add_parser("event", help="Send an event by hand (sleep/shutdown = USB budget, resume = main, presence)")
    b_ev.add_argument("name", choices=["sleep", "shutdown", "resume", "presence"])
    b_ev.add_argument("value", nargs="?", help="Optional value (for presence)")
    b_cfg = bsub.add_parser("config", help="Push ~/.config/lumitron/lumitron.json to the panel")
    b_cfg.add_argument("action", choices=["push"])

    from . import share_cmd

    share_cmd.add_parser(sub)
    from . import image_cmd

    image_cmd.add_parser(sub)
    from . import setup_cmd

    setup_cmd.add_parser(sub)

    p_disp = sub.add_parser("displays", help="List display backends and DDC/CI monitors (read-only, no VCP traffic)")
    p_disp.add_argument("--show-serial", action="store_true", help="Print EDID serial numbers unmasked")

    p_phone = sub.add_parser("phone", help="Print the phone web remote URL and QR code for this panel")
    p_phone.add_argument("--ip", action="store_true", help="Use the panel's LAN IP instead of .local hostname")
    p_phone.add_argument("--no-qr", action="store_true", help="Print the URL without ASCII QR art")

    sub.add_parser("daemon", help="Run the unified background daemon")
    sub.add_parser("test-corner", help="Run a 3-second self-test of corner dimming and sleep inhibition")

    p_inst = sub.add_parser("install", help="Install ~/.local/bin/lumitron, the Lumitron launcher, and enable systemd user service")
    p_inst.add_argument("--no-start", action="store_true", help="Enable service without starting immediately")

    return parser


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "buddy":  # deprecated alias, renamed in the Lumitron refactor
        print("Note: `lumitron buddy` is now `lumitron lumitron`.", file=sys.stderr)
        argv = ["lumitron", *raw[1:]]
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # Keep websockets library quiet unless --debug
    if not args.debug:
        logging.getLogger("websockets").setLevel(logging.WARNING)

    on_linux = oslayer.current().name == "linux"  # the lg-c6 names only ever existed on Linux
    if on_linux and args.command == "install":  # the old daemon must not write to ~/.config/lg-c6 mid-move
        stop_old_service()
    if on_linux:
        try:  # one-time move of ~/.config/lg-c6 and ~/.cache/lg-c6 (pre-rename names)
            migrate_user_dirs()
        except OSError as e:
            logging.getLogger("lumitron_host.migrate").warning("Config/cache migration failed: %s", e)
    stranded = config_stranded() if on_linux else None
    if stranded is not None:
        # Loading the config now would create an empty ~/.config/lumitron and hide the old
        # settings (TV pairing key included) from every later migration attempt.
        print(f"Could not move {stranded} to ~/.config/lumitron; fix the cause (see the log) "
              "or move it by hand, then run lumitron again.", file=sys.stderr)
        return 1

    cfg = AppConfig.load(args.config)

    try:
        if args.command == "install":
            return _run_install(cfg, start_now=not args.no_start)
        if args.command == "displays":
            from .displays.ddcci import report_lines

            print("\n".join(report_lines(cfg, show_serial=args.show_serial)))
            return 0
        if args.command == "phone":
            return _run_phone(cfg, use_ip=args.ip, show_qr=not args.no_qr)
        if args.command == "presence":
            return _run_presence(cfg, as_json=args.json)
        if args.command == "alert":
            return _run_alert(cfg, " ".join(args.message), wake=args.wake)
        if args.command == "mouse":
            return _run_mouse(cfg, args.action)
        if args.command == "screen":
            return _run_screen(cfg, args.action, args.value)
        if args.command == "lumitron":
            return asyncio.run(_run_lumitron(cfg, args))
        if args.command == "setup":
            from . import setup_cmd

            return setup_cmd.run(cfg, args)
        if args.command == "share":
            from . import share_cmd

            return share_cmd.run(cfg, args)
        if args.command == "image":
            from . import image_cmd

            return image_cmd.run(cfg, args)
        if args.command == "pair":
            return asyncio.run(_run_pair(cfg))
        if args.command == "status":
            return asyncio.run(_run_status(cfg))
        if args.command == "daemon":
            daemon = LGC6Daemon(cfg)
            asyncio.run(daemon.run())
            return 0
        if args.command == "test-corner":
            return asyncio.run(_run_test_corner(cfg))
        return asyncio.run(_run_tv_action(cfg, args))
    except KeyboardInterrupt:
        return 130
    except WebOSError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
