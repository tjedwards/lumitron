"""`lumitron image ...`: open, save, grab and list mirror captures via the running daemon.

    lumitron image open <file> [--notify]
    lumitron image grab                       (for a KDE custom shortcut)
    lumitron image list
    lumitron image save <recent-id> <file> [--sendable] [--surprise] [--scale 1|10]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import share_cmd


def _call(cfg: Any, method: str, path: str, header_val: str, payload: dict[str, Any] | None = None,
          timeout: float = 12.0) -> tuple[int, dict[str, Any]] | None:
    url = f"http://127.0.0.1:{cfg.corner.http_port}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"X-Lumitron": header_val}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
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


def open_file(cfg: Any, file_arg: str, *, notify: bool = False) -> int:
    """Open a PNG file (or file:// URL) on the panel through the running daemon."""
    raw = str(file_arg).strip()
    path_val = raw if raw.lower().startswith("file:") else os.path.abspath(raw)
    res = _call(cfg, "POST", "/lumitron/images/open", "open", {"path": path_val, "notify": notify})
    if res is None:
        msg = "Lumitron daemon is not running."
        print(msg, file=sys.stderr)
        if notify:
            share_cmd._notify("Lumitron", msg)
        return 1
    code, body = res
    if code != 200:
        err = str(body.get("error") or f"HTTP {code}")
        print(f"Could not open image: {err}", file=sys.stderr)
        return 1
    print(f"Showing {body.get('w')}x{body.get('h')} image on the panel.")
    return 0


def add_parser(sub: Any) -> None:
    p = sub.add_parser("image", help="Open, save, or grab recent mirror capture PNGs via the daemon")
    isub = p.add_subparsers(dest="image_cmd", required=True)

    p_open = isub.add_parser("open", help="Show a Lumitron PNG (or exact panel-sized PNG) on the panel")
    p_open.add_argument("file", help="Path (or file:// URL) to a .png image")
    p_open.add_argument("--notify", action="store_true", help="Report errors via desktop notification and Manager toast")

    isub.add_parser("grab", help="Save the panel's current screen-mirror frame to the recent list")
    isub.add_parser("list", help="List recent captures")

    p_save = isub.add_parser("save", help="Export a recent capture as a plain or sendable PNG")
    p_save.add_argument("recent_id", help="Recent capture ID (from `lumitron image list`)")
    p_save.add_argument("file", help="Destination .png path")
    p_save.add_argument("--sendable", action="store_true", help="Write a sendable x10 PNG with Lumitron payload")
    p_save.add_argument("--surprise", action="store_true", help="Wrap as a gift image (implies --sendable)")
    p_save.add_argument("--scale", type=int, choices=[1, 10], default=10, help="Plain PNG scale (1 or 10; default 10)")


def run(cfg: Any, args: argparse.Namespace) -> int:
    cmd = args.image_cmd
    if cmd == "open":
        return open_file(cfg, args.file, notify=bool(args.notify))
    if cmd == "grab":
        res = _call(cfg, "POST", "/lumitron/recent/grab", "recent", {})
        if res is None:
            print("Lumitron daemon is not running.", file=sys.stderr)
            return 1
        code, body = res
        if code != 200:
            print(f"Could not save capture: {body.get('error') or code}", file=sys.stderr)
            return 1
        item = body.get("item") or {}
        print(f"Saved {item.get('id')} ({item.get('w')}x{item.get('h')}).")
        return 0
    if cmd == "list":
        res = _call(cfg, "GET", "/lumitron/recent", "recent")
        if res is None:
            print("Lumitron daemon is not running.", file=sys.stderr)
            return 1
        code, body = res
        if code != 200:
            print(f"Could not list recent captures: {body.get('error') or code}", file=sys.stderr)
            return 1
        items = body.get("items") or []
        if not items:
            print("No recent captures.")
            return 0
        for it in items:
            tag = " [surprise]" if it.get("surprise") and not it.get("revealed") else ""
            print(f"{it.get('id')}  {it.get('w')}x{it.get('h')}  {it.get('source')}  {it.get('created')}{tag}")
        return 0
    if cmd == "save":
        surprise = bool(args.surprise)
        sendable = bool(args.sendable) or surprise
        style = "sendable" if sendable else ("plain1x" if args.scale == 1 else "plain10x")
        dest = os.path.abspath(args.file)
        res = _call(cfg, "POST", "/lumitron/images/save", "save", {
            "recent_id": args.recent_id,
            "dest": dest,
            "style": style,
            "surprise": surprise,
        })
        if res is None:
            print("Lumitron daemon is not running.", file=sys.stderr)
            return 1
        code, body = res
        if code != 200:
            print(f"Could not save PNG: {body.get('error') or code}", file=sys.stderr)
            return 1
        print(f"Saved {body.get('path')} ({body.get('bytes')} bytes).")
        return 0
    return 2
