"""`lumitron share ...`, the daemon's POST /lumitron/share and the Linux `lumitron://` link handler.

    lumitron share encode picture.png [--size 21x32] [--loops 2] [--delay 120] [--bare|--app]
    lumitron share send <code-or-link>        (via the daemon if it runs, else straight to the panel)
    lumitron share open lumitron://p/<data>   (what the desktop runs when a "Send to Lumitron" link is clicked)
    lumitron share register                   (install the x-scheme-handler; `lumitron install` does it too)
    lumitron share dismiss | replay           (the panel's corner badge off / play the last picture again)
"""

from __future__ import annotations

import argparse
import asyncio
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from . import oslayer
from . import sharecode as sc
from .lumitron_client import LumitronError

HANDLER_DESKTOP = "lumitron-share.desktop"
SCHEME_MIME = "x-scheme-handler/lumitron"


# --- daemon route -------------------------------------------------------------------------------

async def http_share(ctl: Any, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """POST /lumitron/share {"code": "<code or link>"}: decode, fit to the panel and show it."""
    code = data.get("code")
    if not isinstance(code, str) or not code.strip():
        return 400, {"error": 'POST {"code": "<share code or link>"}'}
    try:
        pic = sc.decode(code)
    except sc.ShareCodeError as e:
        return 400, {"error": f"not a valid share code ({e})"}
    host, pong = ctl.host, ctl.pong
    if host is None or pong is None:
        return 503, {"error": "no panel found yet"}
    try:
        fitted = sc.fit(pic, pong.cols, pong.rows)
    except sc.ShareCodeError as e:
        return 400, {"error": str(e)}
    sent = ctl.keeper.sent.get("scene")
    lease = sent[0] if sent else ctl._want_lease
    if lease is not None:
        return 409, {"error": f"the panel is showing {lease!r} for the PC (screen mirror or lock/idle): try later"}
    try:
        reply = await ctl._tcp_call(lambda: sc.send_to_panel(ctl.client, host, pong.cols, pong.rows, fitted))
    except (LumitronError, OSError, asyncio.TimeoutError) as e:
        return 502, {"error": f"could not send the picture: {e}"}
    if not reply.get("ok"):
        return 502, {"error": str(reply.get("error") or "the panel refused the picture")}
    return 200, {"ok": True, "w": fitted.w, "h": fitted.h, "frames": len(fitted.frames),
                 "play_s": reply.get("play_s")}


# --- CLI ----------------------------------------------------------------------------------------

def _size(text: str) -> tuple[int, int]:
    try:
        w, h = (int(v) for v in text.lower().split("x"))
    except ValueError:
        raise argparse.ArgumentTypeError("size is WxH, e.g. 21x32") from None
    if not (1 <= w <= sc.MAX_W and 1 <= h <= sc.MAX_H):
        raise argparse.ArgumentTypeError(f"size must be within {sc.MAX_W}x{sc.MAX_H}")
    return w, h


def add_parser(sub: Any) -> None:
    p = sub.add_parser("share", help="Share codes: send small pictures to friends' panels as a code or link")
    ssub = p.add_subparsers(dest="share_cmd", required=True)
    e = ssub.add_parser("encode", help="Make a share link from an image (PNG/GIF; any format with Pillow)")
    e.add_argument("image", type=Path)
    e.add_argument("--size", type=_size, help="Resize (nearest neighbour) to WxH, e.g. 21x32 or 11x16 (needs Pillow)")
    e.add_argument("--loops", type=int, default=0, help="Animation: times to play (0 = the panel's default)")
    e.add_argument("--delay", type=int, help="Animation: ms per frame (default: from the file, else 100)")
    form = e.add_mutually_exclusive_group()
    form.add_argument("--bare", action="store_true", help="Print the bare code instead of the preview link")
    form.add_argument("--app", action="store_true", help="Print the lumitron:// link")
    s = ssub.add_parser("send", help="Show a share code or link on your panel")
    s.add_argument("code", nargs="+", help="The code or link (quote it, or pass it in pieces)")
    o = ssub.add_parser("open", help="Handler for lumitron:// links (shows the picture, reports by notification)")
    o.add_argument("uri")
    ssub.add_parser("register", help="Register this app as the lumitron:// link handler (Linux)")
    ssub.add_parser("dismiss", help="Turn off the panel's new-picture badge")
    ssub.add_parser("replay", help="Play the last received picture again")


def run(cfg: Any, args: argparse.Namespace) -> int:
    import asyncio

    cmd = args.share_cmd
    if cmd == "encode":
        return _encode(args)
    if cmd == "register":
        from .cli import APPLICATIONS_DIR, LOCAL_BIN

        exe = LOCAL_BIN if LOCAL_BIN.exists() else Path(sys.argv[0]).resolve()
        print(register_handler(APPLICATIONS_DIR, exe))
        return 0
    if cmd in ("dismiss", "replay"):
        ok, msg = asyncio.run(_picture_action(cmd))
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    text = " ".join(args.code) if cmd == "send" else args.uri
    ok, msg = asyncio.run(send_text(cfg, text))
    print(msg, file=sys.stdout if ok else sys.stderr)
    if cmd == "open":
        _notify("Lumitron", msg)
    return 0 if ok else 1


def _encode(args: argparse.Namespace) -> int:
    try:
        pic = sc.from_image(args.image, size=args.size, loops=args.loops, delay_ms=args.delay)
        if len(pic.frames) == 1:
            pic.loops = pic.delay_ms = 0
        data = sc.encode(pic)
    except (sc.ShareCodeError, OSError) as e:
        print(f"Cannot encode {args.image}: {e}", file=sys.stderr)
        return 1
    print(data if args.bare else sc.app_link(data) if args.app else sc.link(data))
    kind = f"{len(pic.frames)} frames" if len(pic.frames) > 1 else "still"
    print(f"{pic.w}x{pic.h}, {kind}, {len(pic.palette)} colours, {len(data)} characters", file=sys.stderr)
    return 0


async def send_text(cfg: Any, text: str) -> tuple[bool, str]:
    """Show a code/link on the panel: through the running daemon, else straight over the LAN."""
    try:
        pic = sc.decode(text)
    except sc.ShareCodeError as e:
        return False, f"Not a valid share code ({e})."
    from .cli import _daemon_lumitron, _daemon_lumitron_call

    view = _daemon_lumitron(cfg)
    if view is not None and view.get("enabled"):
        res = _daemon_lumitron_call(cfg, "POST", "/lumitron/share", {"code": text}, timeout=10.0)
        if res is not None:
            code, body = res
            if code == 200:
                return True, f"Showing a {body.get('w')}x{body.get('h')} picture on the panel."
            return False, f"Could not show it: {body.get('error') or code}"
    return await _send_direct(pic)


async def _send_direct(pic: sc.Picture) -> tuple[bool, str]:
    from .cli import _lumitron_host
    from .lumitron import LumitronClient, LumitronError, load_lumitron_file

    pc = load_lumitron_file().pc
    async with LumitronClient(pc.token) as client:
        host = await _lumitron_host(None, client, pc, None)
        if host is None:
            return False, "No Lumitron panel found on the LAN."
        found = await client.discover([host], sweep=False, wait_s=0.6)
        pong = found.get(host)
        if pong is None:
            return False, f"The panel at {host} did not answer."
        try:
            reply = await sc.send_to_panel(client, host, pong.cols, pong.rows, pic)
        except sc.ShareCodeError as e:
            return False, str(e)
        except (LumitronError, OSError, TimeoutError) as e:
            return False, f"Lumitron at {host}: {e}"
    if reply.get("ok"):
        return True, "Showing the picture on the panel."
    return False, f"The panel refused it: {reply.get('error')}"


async def _picture_action(action: str) -> tuple[bool, str]:
    from .cli import _lumitron_host
    from .lumitron import LumitronClient, LumitronError, load_lumitron_file

    pc = load_lumitron_file().pc
    async with LumitronClient(pc.token) as client:
        host = await _lumitron_host(None, client, pc, None)
        if host is None:
            return False, "No Lumitron panel found on the LAN."
        try:
            r = await client.request(host, "picture", action=action)
        except (LumitronError, OSError, TimeoutError) as e:
            return False, f"Lumitron at {host}: {e}"
    if r.get("ok"):
        return True, "Badge off." if action == "dismiss" else f"Playing it again ({r.get('play_s')} s)."
    err = r.get("error")
    return False, "This panel's firmware has no pictures yet (update it)." if err == "unknown cmd" else f"Refused: {err}"


def _run_coro_sync(coro_fn: Any) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(coro_fn())
        return
    err: BaseException | None = None

    def _runner() -> None:
        nonlocal err
        try:
            asyncio.run(coro_fn())
        except BaseException as exc:  # noqa: BLE001
            err = exc

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    t.join(timeout=5.0)
    if err is not None:
        raise err


def _notify(title: str, body: str) -> None:
    """Show a desktop notification (notify-send on Linux, oslayer notifier elsewhere); never raise."""
    try:
        layer = oslayer.current()
    except Exception:  # noqa: BLE001
        return
    if getattr(layer, "name", None) == "linux":
        exe = shutil.which("notify-send")
        if exe:
            try:
                subprocess.run([exe, "--app-name=Lumitron", "--", title, body], check=False, timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass
        return
    prepare = getattr(layer, "prepare_app", None)
    if prepare is not None:
        try:
            prepare()
        except Exception:  # noqa: BLE001
            pass
    try:
        notifier = layer.notifier()
        _run_coro_sync(lambda: notifier.notify(title, body))
    except Exception:  # noqa: BLE001
        pass


# --- link handler -----------------------------------------------------------------------------

def _exec_arg(s: str) -> str:
    """One Exec= argument per the Desktop Entry spec: Exec quoting first ("`$\\ get a backslash inside
    double quotes), then the string-value escape of every backslash; a literal % is doubled."""
    if any(c in s for c in "\n\r"):
        raise ValueError("a newline cannot be put in a .desktop Exec line")
    if any(c in s for c in ' \t"\'\\><~|&;$*?#()`'):
        s = '"' + "".join("\\" + c if c in '"`$\\' else c for c in s) + '"'
    return s.replace("\\", "\\\\").replace("%", "%%")


def handler_desktop_entry(exe: Path) -> str:
    # %u is one argument, passed without a shell; "--" stops option parsing so the URI is never a flag
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Name=Lumitron share link",
        "Comment=Show a Lumitron share code on your panel",
        f"Exec={_exec_arg(str(exe))} share open -- %u",
        "MimeType=x-scheme-handler/lumitron;",
        "NoDisplay=true",
        "Terminal=false",
        "",
    ])


def register_handler(apps_dir: Path, exe: Path) -> str:
    apps_dir.mkdir(parents=True, exist_ok=True)
    dst = apps_dir / HANDLER_DESKTOP
    dst.write_text(handler_desktop_entry(exe), encoding="utf-8")
    xdg = shutil.which("xdg-mime")
    if xdg:
        subprocess.run([xdg, "default", HANDLER_DESKTOP, SCHEME_MIME], check=False)
    udb = shutil.which("update-desktop-database")
    if udb:
        subprocess.run([udb, str(apps_dir)], check=False, capture_output=True)
    return f"Registered the lumitron:// handler: {dst}" + ("" if xdg else " (xdg-mime not found: set it by hand)")
