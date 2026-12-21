"""Tests for daemon image/recent routes, CSRF guards, SSRF guards, hold_screen_still, reveal, W17, and lumitron_app."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lumitron_host import daemon as dm
from lumitron_host import desktop_app
from lumitron_host import image_ops
from lumitron_host import imagefile as img
from lumitron_host import sharecode as sc
from lumitron_host.config import AppConfig
from lumitron_host.lumitron import LumitronController
from lumitron_host.lumitron_client import Pong
from lumitron_host.lumitron_config import PcSettings
from lumitron_host.lumitron_rules import Inputs, resolve
from lumitron_host.recent import RecentStore
from lumitron_host.screen import ScreenMirror

ENTRY = Path(__file__).resolve().parents[1] / "packaging" / "windows" / "lumitron_app.py"


def _load_entry():
    spec = importlib.util.spec_from_file_location("lumitron_app_test_images", ENTRY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rgb(val: int, w: int = 21, h: int = 32) -> bytes:
    return bytes((val, (val + 50) & 0xFF, (val + 100) & 0xFF)) * (w * h)


async def _raw_http(port: int, req: bytes) -> tuple[int, dict]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(req)
    await writer.drain()
    raw = await reader.read()
    writer.close()
    await writer.wait_closed()
    head, _, body = raw.partition(b"\r\n\r\n")
    status = int(head.splitlines()[0].split()[1])
    return status, json.loads(body.decode("utf-8")) if body.strip() else {}


def _http_req(method: str, path: str, body: dict | None = None, headers: dict[str, str] | None = None) -> bytes:
    raw = json.dumps(body).encode("utf-8") if body is not None else b""
    hdrs = {"Host": "127.0.0.1"}
    if body is not None:
        hdrs["Content-Type"] = "application/json"
        hdrs["Content-Length"] = str(len(raw))
    if headers:
        hdrs.update(headers)
    lines = [f"{method} {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in hdrs.items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + raw


def _make_daemon(tmp: Path) -> dm.LGC6Daemon:
    d = dm.LGC6Daemon.__new__(dm.LGC6Daemon)
    d.cfg = AppConfig(config_path=tmp / "config.toml")
    d.cfg.save = lambda: None
    d.os = SimpleNamespace(name="linux", paths=SimpleNamespace(data_dir=tmp), activate_window=mock.AsyncMock(return_value=True))
    d.screen_locked = False
    d.corner_parked = False
    d.idle_active = False
    d.away_idle = False
    d.suspending = False
    d.away_since = None
    d.parked_since = None
    d._idle_since = None
    d.screen_mirror = ScreenMirror(d.cfg.screen)
    d.recent_store = RecentStore(tmp, keep=5)
    d._ui_focus = {"seq": 0, "tab": None, "scene": None, "toast": None}
    d._reveal_tasks = set()
    d.notifications = []

    async def fake_notify(title, body):
        d.notifications.append((title, body))
        return True

    d._send_desktop_notification = fake_notify
    d._open_ui_calls = []

    async def fake_open_ui(tab=None, scene=None, *, record_focus=True):
        if record_focus and (tab is not None or scene is not None):
            d._request_ui_focus(tab=tab, scene=scene)
        d._open_ui_calls.append((tab, scene, record_focus))
        return 200, {"ok": True, "action": "activated"}

    d._open_lumitron_ui = fake_open_ui

    ctl = LumitronController(d._lumitron_inputs, config_path=tmp / "lumitron.json", state_path=tmp / "state.json")
    ctl.host = "192.0.2.50"
    ctl.pong = Pong(proto=1, device_id="panel-1", cols=21, rows=32, boot_id=1)
    ctl.panel = {"scene": "fire", "pending": None}
    ctl.started = True
    ctl._state_at = time.monotonic()
    d.lumitron = ctl
    return d


class LockIdlePrecedenceTests(unittest.TestCase):
    def test_w17_lock_and_idle_win_over_held_still_and_clear_still_until(self) -> None:
        pc = PcSettings()
        pc.screen_scene = "screen"
        for action in ("dim", "blank"):
            pc.lock_idle = {"action": action, "level": 0.2}
            for pres in ("locked", "away_idle"):
                intent = resolve(pc, Inputs(pres, "off", still_active=True))
                self.assertNotEqual(intent.scene, "screen", (action, pres))
                if action == "blank":
                    self.assertEqual(intent.scene, "blank")
                else:
                    self.assertEqual(intent.dim, 0.2)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            state = {"presence": "present"}
            ctl = LumitronController(
                lambda: Inputs(presence=state["presence"]),
                config_path=p / "lumitron.json",
                state_path=p / "state.json",
            )
            ctl.note_screen_still()
            self.assertTrue(ctl.current_inputs().still_active)
            state["presence"] = "locked"
            self.assertFalse(ctl.current_inputs().still_active)
            self.assertEqual(ctl.still_until, 0.0)


class SafetyGuardsTests(unittest.TestCase):
    def test_unc_device_and_remote_file_urls_refused(self) -> None:
        for bad in (
            r"\\server\share\a.png",
            "//server/share/a.png",
            r"\\.\NUL",
            r"\\?\C:\foo.png",
            "file://server/share/a.png",
            "",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    image_ops.resolve_local_path(bad)

        # file://localhost/tmp/x.png and file:///tmp/x.png are allowed
        self.assertEqual(image_ops.resolve_local_path("file:///tmp/x.png"), Path("/tmp/x.png"))
        self.assertEqual(image_ops.resolve_local_path("file://localhost/tmp/x.png"), Path("/tmp/x.png"))

    def test_save_refuses_non_png_and_symlinks(self) -> None:
        png = img.write_png(4, 4, _rgb(1, 4, 4))
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            with self.assertRaises(ValueError):
                image_ops.save_png_atomic(str(d / "out.jpg"), png)
            target = d / "real.png"
            target.write_bytes(png)
            link = d / "link.png"
            try:
                link.symlink_to(target)
            except OSError as e:  # Windows without Developer Mode/admin: no symlink privilege (WinError 1314)
                self.skipTest(f"cannot create a symlink here: {e}")
            with self.assertRaises(ValueError):
                image_ops.save_png_atomic(str(link), png)
            ok = image_ops.save_png_atomic(str(d / "ok.png"), png)
            self.assertEqual(ok.read_bytes(), png)

    def test_ssrf_guards_on_https_urls(self) -> None:
        with self.assertRaises(img.ImageFileError):
            image_ops.fetch_https_png("http://example.com/a.png")
        with self.assertRaises(img.ImageFileError):
            image_ops.fetch_https_png("https://user:pass@example.com/a.png")
        for private_ip in ("127.0.0.1", "10.0.0.1", "192.168.1.5", "169.254.169.254", "::1"):
            fake_info = [(socket.AF_INET6 if ":" in private_ip else socket.AF_INET,
                          socket.SOCK_STREAM, 6, "", (private_ip, 443))]
            with mock.patch("lumitron_host.image_ops.socket.getaddrinfo", return_value=fake_info):
                with self.assertRaises(img.ImageFileError):
                    image_ops.resolve_global_addrs("evil.test", 443)


class DaemonImageRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def test_csrf_guards_on_all_new_routes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = _make_daemon(Path(tmp))
            srv = await asyncio.start_server(d._handle_http_client, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            try:
                cases = [
                    ("GET", "/lumitron/recent", None),
                    ("DELETE", "/lumitron/recent", {"id": "r-20261226-153012-aaaa"}),
                    ("POST", "/lumitron/recent/grab", {}),
                    ("POST", "/lumitron/images/open", {"path": "/tmp/nope.png"}),
                    ("POST", "/lumitron/images/save", {"recent_id": "r-20261226-153012-aaaa", "dest": "/tmp/a.png"}),
                    ("POST", "/lumitron/images/copy", {"recent_id": "r-20261226-153012-aaaa"}),
                ]
                for method, path, body in cases:
                    # Missing X-Lumitron -> 403
                    code, _ = await _raw_http(port, _http_req(method, path, body))
                    self.assertEqual(code, 403, (method, path, "no header"))
                    # Present Origin -> 403 even with X-Lumitron
                    code, _ = await _raw_http(port, _http_req(method, path, body,
                                                              {"X-Lumitron": "recent", "Origin": "https://evil.example"}))
                    self.assertEqual(code, 403, (method, path, "origin"))
                # Valid GET /lumitron/recent with X-Lumitron and no Origin -> 200
                code, res = await _raw_http(port, _http_req("GET", "/lumitron/recent", None, {"X-Lumitron": "recent"}))
                self.assertEqual(code, 200)
                self.assertEqual(res["items"], [])
                # Valid DELETE via query string (Qt QML XHR drops bodies on DELETE)
                it = d.recent_store.add(4, 4, _rgb(7, 4, 4), source="save-now")
                code, res = await _raw_http(
                    port,
                    _http_req("DELETE", f"/lumitron/recent?id={it['id']}", None, {"X-Lumitron": "manager"}),
                )
                self.assertEqual(code, 200)
                self.assertEqual(res["items"], [])
            finally:
                srv.close()
                await srv.wait_closed()

    async def test_hold_screen_still_from_streaming_has_no_release_gap_and_600s_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = _make_daemon(Path(tmp))
            d.lumitron.pc.still_hold_s = 0.0  # D4: 600s fallback when 0
            d.screen_mirror.state = "streaming"
            observed_inputs: list[Inputs] = []

            def stop_and_check():
                d.screen_mirror.force_off_sync()
                observed_inputs.append(d.lumitron.current_inputs())

            before = time.monotonic()
            until = d.lumitron.hold_screen_still(stop_and_check)
            self.assertGreaterEqual(until - before, 599.0)
            # At the exact instant mirror became 'off', still_active was ALREADY True (no release blink)
            self.assertEqual(observed_inputs[0].screen_state, "off")
            self.assertTrue(observed_inputs[0].still_active)
            self.assertEqual(d.lumitron.resolve_now(observed_inputs[0]).scene, "screen")

    async def test_open_refused_while_locked_or_idle_for_dim_and_blank(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            f = p / "pic.png"
            f.write_bytes(img.render_style(21, 32, _rgb(7), "sendable"))
            d = _make_daemon(p)
            d.screen_mirror.show = mock.AsyncMock(return_value={"ok": True, "boot": 1})
            for action in ("dim", "blank"):
                d.lumitron.pc.lock_idle = {"action": action, "level": 0.2}
                for locked, idle in ((True, False), (False, True)):
                    d.screen_locked, d.idle_active = locked, idle
                    code, body = await d.open_image({"path": str(f), "notify": True})
                    self.assertEqual(code, 409, (action, locked, idle))
                    self.assertIn("unlock", body["error"])
            d.screen_mirror.show.assert_not_called()
            self.assertTrue(d.notifications)
            self.assertGreater(d._ui_focus["seq"], 0)
            self.assertIn("unlock", d._ui_focus["toast"])

    async def test_surprise_reveal_requires_shown_plus_fresh_poll_plus_hold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            f = p / "gift.png"
            f.write_bytes(img.render_style(21, 32, _rgb(42), "sendable", surprise=True))
            d = _make_daemon(p)
            d.cfg.screen.save_on_click = False  # D6: surprises stored even when save_on_click is off!
            d.screen_mirror.show = mock.AsyncMock(return_value={"ok": True, "boot": 1})

            with mock.patch.object(dm, "REVEAL_HOLD_S", 0.05), mock.patch.object(dm, "REVEAL_POLL_TIMEOUT_S", 1.0):
                code, body = await d.open_image({"path": str(f)})
                self.assertEqual(code, 200)
                item_id = body["item"]["id"]
                self.assertFalse(body["item"]["revealed"])
                self.assertNotIn("url", body["item"])

                # Panel still hasn't had a fresh poll after shown_at -> stays unrevealed
                await asyncio.sleep(0.08)
                self.assertFalse(d.recent_store.list_items()[0]["revealed"])

                # Simulate fresh poll reporting screen scene with no pending
                d.lumitron.panel = {"scene": "screen", "pending": None}
                d.lumitron._state_at = time.monotonic() + 0.001
                await asyncio.sleep(0.2)
                self.assertTrue(d.recent_store.list_items()[0]["revealed"])
                self.assertIn("url", d.recent_store.list_items()[0])
                self.assertEqual(d.recent_store.list_items()[0]["id"], item_id)

    async def test_can_grab_gate_and_save_on_click(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = _make_daemon(Path(tmp))
            d.lumitron.pc.screen_scene = "custom_screen"
            d.lumitron.panel = {"scene": "custom_screen"}
            d.lumitron.keeper.mark_sent("scene", "custom_screen", time.monotonic())
            self.assertTrue(d.can_grab_screen())

            d.screen_mirror.paused = True
            self.assertFalse(d.can_grab_screen())
            d.screen_mirror.paused = False

            for st in ("starting", "selecting"):
                d.screen_mirror.state = st
                self.assertFalse(d.can_grab_screen())
            d.screen_mirror.state = "off"

            d.lumitron.panel = {"scene": "fire"}
            self.assertFalse(d.can_grab_screen())

            # Grab endpoint: first save adds it; second save of identical frame deduplicates
            d.lumitron.panel = {"scene": "custom_screen"}
            d.screen_mirror.grab = mock.AsyncMock(return_value=(21, 32, _rgb(99)))
            code, res = await d.grab_recent_image()
            self.assertEqual(code, 200)
            self.assertFalse(res["already_saved"])
            self.assertEqual(res["item"]["source"], "save-now")
            d.screen_mirror.grab.assert_awaited_once_with("192.0.2.50")

            code2, res2 = await d.grab_recent_image()
            self.assertEqual(code2, 200)
            self.assertTrue(res2["already_saved"])
            self.assertEqual(res2["item"]["id"], res["item"]["id"])
            self.assertEqual(len(d.recent_store.list_items()), 1)

            # Different frame saves as a new capture
            d.screen_mirror.grab = mock.AsyncMock(return_value=(21, 32, _rgb(100)))
            code3, res3 = await d.grab_recent_image()
            self.assertEqual(code3, 200)
            self.assertFalse(res3["already_saved"])
            self.assertEqual(len(d.recent_store.list_items()), 2)

    async def test_copy_recent_image_respects_style_surprise_and_unrevealed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = _make_daemon(Path(tmp))
            it = d.recent_store.add(21, 32, _rgb(55), source="save-now", surprise=False, revealed=True)
            unrev = d.recent_store.add(21, 32, _rgb(66), source="loaded", surprise=True, revealed=False)
            copied: list[tuple[bytes, tuple | None]] = []

            def fake_copy(png_bytes, rgb_info=None):
                copied.append((png_bytes, rgb_info))

            with mock.patch("lumitron_host.image_ops.copy_png_to_clipboard", side_effect=fake_copy):
                code, _ = await d.copy_recent_image({"recent_id": unrev["id"], "style": "sendable"})
                self.assertEqual(code, 409)
                self.assertEqual(copied, [])

                code, body = await d.copy_recent_image({"recent_id": it["id"], "style": "sendable", "surprise": True})
                self.assertEqual(code, 200)
                self.assertTrue(body["ok"])
                self.assertEqual(len(copied), 1)
                dec = img.decode_png_bytes(copied[0][0])
                self.assertTrue(dec.surprise)
                self.assertEqual(dec.rgb, _rgb(55))

    async def test_open_image_from_clipboard_png_and_dib(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = _make_daemon(Path(tmp))
            d.screen_mirror.show = mock.AsyncMock(return_value={"ok": True, "boot": 1})
            png = img.render_style(21, 32, _rgb(77), "sendable")
            with mock.patch("lumitron_host.image_ops.read_clipboard_image", return_value=("png", png)):
                code, body = await d.open_image({"clipboard": True})
            self.assertEqual(code, 200)
            self.assertEqual((body["w"], body["h"]), (21, 32))
            d.screen_mirror.show.assert_awaited_once_with("192.0.2.50", 21, 32, _rgb(77))

            # Windows CF_DIB -> PNG round trip
            dib = image_ops._rgb_to_dib(21, 32, _rgb(88))
            dib_png = image_ops._dib_to_png(dib)
            self.assertEqual(img.decode_png_bytes(dib_png).rgb, _rgb(88))

    async def test_open_image_from_clipboard_share_code_forms(self) -> None:
        pic = sc.Picture(21, 32, [(0, 0, 0), (255, 0, 0)], [bytes([0, 1] * (21 * 16))])
        bare = sc.encode(pic)
        for label, clip_text in (
            ("bare", bare),
            ("preview", sc.link(bare)),
            ("app", sc.app_link(bare)),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                d = _make_daemon(Path(tmp))
                d.lumitron.pc.screen_scene = None  # share codes do not need screen_scene
                d.screen_mirror.show = mock.AsyncMock(return_value={"ok": True, "boot": 1})
                tcp_calls = []

                async def fake_tcp(host, cmd, body=None, timeout=5.0, limit=1 << 18, extra=None):
                    tcp_calls.append((host, cmd, body, extra))
                    return {"ok": True, "play_s": 4.0, "v": 1}

                d.lumitron.client.tcp_command = fake_tcp
                with mock.patch("lumitron_host.image_ops.read_clipboard_image", return_value=("share", clip_text)):
                    code, body = await d.open_image({"clipboard": True, "notify": True})
                self.assertEqual(code, 200)
                self.assertEqual((body["ok"], body["w"], body["h"], body["frames"], body["play_s"]),
                                 (True, 21, 32, 1, 4.0))
                self.assertEqual(len(tcp_calls), 1)
                self.assertEqual((tcp_calls[0][0], tcp_calls[0][1], tcp_calls[0][3]),
                                 ("192.0.2.50", "show_picture", {"fmt": 1}))
                self.assertEqual(tcp_calls[0][2], sc.wire_body(sc.fit(sc.decode(clip_text), 21, 32)))
                d.screen_mirror.show.assert_not_called()
                self.assertEqual(d.recent_store.list_items(), [])
                self.assertEqual(d._open_ui_calls, [])
                self.assertEqual(d.notifications, [])

    async def test_open_image_from_clipboard_share_code_error_notifies(self) -> None:
        pic = sc.Picture(21, 32, [(0, 0, 0), (255, 0, 0)], [bytes([0, 1] * (21 * 16))])
        bare = sc.encode(pic)
        with tempfile.TemporaryDirectory() as tmp:
            d = _make_daemon(Path(tmp))
            d.lumitron.pong = Pong(proto=1, device_id="panel-1", cols=11, rows=15, boot_id=1)
            d.lumitron.client.tcp_command = mock.AsyncMock(return_value={"ok": True})
            with mock.patch("lumitron_host.image_ops.read_clipboard_image", return_value=("share", bare)):
                code, body = await d.open_image({"clipboard": True, "notify": True})
            self.assertEqual(code, 400)
            self.assertIn("21x32", body["error"])
            d.lumitron.client.tcp_command.assert_not_called()
            self.assertTrue(d.notifications)
            self.assertIn("21x32", d._ui_focus["toast"])

        with tempfile.TemporaryDirectory() as tmp:
            d = _make_daemon(Path(tmp))
            d.lumitron.keeper.mark_sent("scene", "blank", time.monotonic())
            with mock.patch("lumitron_host.image_ops.read_clipboard_image", return_value=("share", sc.link(bare))):
                code, body = await d.open_image({"clipboard": True, "notify": True})
            self.assertEqual(code, 409)
            self.assertTrue(d.notifications)
            self.assertEqual(d._ui_focus["toast"], body["error"])


class ClipboardReaderShareCodeTests(unittest.TestCase):
    def setUp(self) -> None:
        pic = sc.Picture(21, 32, [(0, 0, 0), (0, 255, 0)], [bytes([0, 1] * (21 * 16))])
        self.bare = sc.encode(pic)

    def test_parse_clipboard_text_share_forms_and_existing_inputs(self) -> None:
        wrapped = "  " + self.bare[:8] + "\n\t" + self.bare[8:] + "  "
        for text in (
            self.bare,
            wrapped,
            sc.link(self.bare),
            f"http://localhost/p/# {self.bare}",
            f"https://example.test/lumitron/p/index.html?v=1#{self.bare}",
            sc.app_link(self.bare),
            sc.app_link(self.bare) + "/",
            "https://tjedwards.github.io/lumitron/p#broken",
            "lumitron://p/broken",
        ):
            with self.subTest(text=text[:40]):
                self.assertEqual(image_ops._parse_uri_or_url_text(text), ("share", text))

        self.assertEqual(
            image_ops._parse_uri_or_url_text("# comment\nfile:///tmp/pic.png\n"),
            ("path", "file:///tmp/pic.png"),
        )
        self.assertEqual(
            image_ops._parse_uri_or_url_text("https://example.com/pic.png"),
            ("url", "https://example.com/pic.png"),
        )
        for plain in ("", "hello world", "http://example.com/pic.png", "not a code!"):
            self.assertIsNone(image_ops._parse_uri_or_url_text(plain))

    def test_read_clipboard_image_all_os_paths_share_code_and_png(self) -> None:
        link = sc.link(self.bare)

        # Windows: CF_UNICODETEXT share code and PNG priority
        utf16_payload = (link + "\x00").encode("utf-16-le")
        for has_png, want in ((False, ("share", link)), (True, ("png", b"\x89PNG-data"))):
            user32 = SimpleNamespace(
                OpenClipboard=mock.Mock(return_value=1),
                CloseClipboard=mock.Mock(return_value=1),
                RegisterClipboardFormatW=mock.Mock(side_effect=lambda name: 49999 if name == "PNG" else 0),
                IsClipboardFormatAvailable=mock.Mock(
                    side_effect=lambda fmt, hp=has_png: (1 if hp else 0) if fmt == 49999 else (1 if fmt == 13 else 0)
                ),
                GetClipboardData=mock.Mock(side_effect=lambda fmt: fmt),
            )
            kernel32 = SimpleNamespace(
                GlobalSize=mock.Mock(side_effect=lambda h: len(b"\x89PNG-data" if h == 49999 else utf16_payload)),
                GlobalLock=mock.Mock(side_effect=lambda h: h),
                GlobalUnlock=mock.Mock(return_value=1),
            )
            shell32 = SimpleNamespace(DragQueryFileW=mock.Mock(return_value=0))

            def fake_windll(name, **_kw):
                return {"user32": user32, "kernel32": kernel32, "shell32": shell32}[name]

            def fake_string_at(ptr, size):
                return (b"\x89PNG-data" if ptr == 49999 else utf16_payload)[:size]

            with mock.patch.object(sys, "platform", "win32"), \
                    mock.patch("ctypes.WinDLL", side_effect=fake_windll, create=True), \
                    mock.patch("ctypes.string_at", side_effect=fake_string_at):
                self.assertEqual(image_ops.read_clipboard_image(), want)

        # Wayland wl-paste fallback
        def fake_wl_run(cmd, **_kw):
            if "--type" in cmd and "image/png" in cmd:
                return subprocess.CompletedProcess(cmd, 1, b"", b"")
            if "--type" in cmd and "text/uri-list" in cmd:
                return subprocess.CompletedProcess(cmd, 1, b"", b"")
            return subprocess.CompletedProcess(cmd, 0, sc.app_link(self.bare).encode("utf-8"), b"")

        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=True), \
                mock.patch.object(image_ops, "_read_clipboard_wayland_native", return_value=None), \
                mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name == "wl-paste" else None), \
                mock.patch("subprocess.run", side_effect=fake_wl_run):
            self.assertEqual(image_ops.read_clipboard_image(), ("share", sc.app_link(self.bare)))

        # X11 xclip
        def fake_xclip_run(cmd, **_kw):
            if "UTF8_STRING" in cmd:
                return subprocess.CompletedProcess(cmd, 0, self.bare.encode("utf-8"), b"")
            return subprocess.CompletedProcess(cmd, 1, b"", b"")

        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True), \
                mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name == "xclip" else None), \
                mock.patch("subprocess.run", side_effect=fake_xclip_run):
            self.assertEqual(image_ops.read_clipboard_image(), ("share", self.bare))

        # X11 xsel fallback
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True), \
                mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name == "xsel" else None), \
                mock.patch("subprocess.run", return_value=subprocess.CompletedProcess(["xsel"], 0, link.encode("utf-8"), b"")):
            self.assertEqual(image_ops.read_clipboard_image(), ("share", link))

        # macOS pbpaste
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name == "pbpaste" else None), \
                mock.patch("subprocess.run", return_value=subprocess.CompletedProcess(["pbpaste"], 0, link.encode("utf-8"), b"")):
            self.assertEqual(image_ops.read_clipboard_image(), ("share", link))


class WindowsLauncherFileArgTests(unittest.TestCase):
    def test_png_argv_forwards_when_running_and_skips_cli(self) -> None:
        app = _load_entry()
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "shot.png"
            png.write_bytes(img.write_png(4, 4, _rgb(1, 4, 4)))
            with mock.patch.object(app, "_hold_app_mutex", return_value=(123, False)), \
                    mock.patch.object(app, "_release_mutex") as rel, \
                    mock.patch.object(app, "_forward_open_image", return_value=True) as fwd, \
                    mock.patch("lumitron_host.cli.main", side_effect=AssertionError("cli_main must not run")):
                rc = app.main(["Lumitron.exe", str(png)])
            self.assertEqual(rc, 0)
            rel.assert_called_once_with(123)
            fwd.assert_called_once_with(os.path.abspath(str(png)))

    def test_non_png_shows_toast_and_exits_1(self) -> None:
        app = _load_entry()
        with tempfile.TemporaryDirectory() as tmp:
            txt = Path(tmp) / "notes.txt"
            txt.write_text("hello", encoding="utf-8")
            with mock.patch.object(app, "_notify_non_png") as notify, \
                    mock.patch("lumitron_host.cli.main", side_effect=AssertionError("cli_main must not run")):
                rc = app.main(["Lumitron.exe", str(txt)])
            self.assertEqual(rc, 1)
            notify.assert_called_once_with(str(txt))

    def test_first_start_with_png_skips_pending_update_and_passes_open_path(self) -> None:
        app = _load_entry()
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "shot.png"
            png.write_bytes(img.write_png(4, 4, _rgb(1, 4, 4)))
            with mock.patch.object(app, "_hold_app_mutex", return_value=(123, True)), \
                    mock.patch("lumitron_host.host_update.apply_pending_at_startup",
                               side_effect=AssertionError("must skip pending update")), \
                    mock.patch("lumitron_host.desktop_app.run", return_value=0) as run_mock:
                rc = app.main(["Lumitron.exe", str(png)])
            self.assertEqual(rc, 0)
            run_mock.assert_called_once_with([], open_path=os.path.abspath(str(png)))

    def test_schedule_open_path_waits_for_http_and_discovery(self) -> None:
        opened = []

        class StubDaemon:
            def __init__(self):
                self._stop_event = asyncio.Event()
                self._http_server = None
                self.lumitron = SimpleNamespace(host=None, pong=None)

            async def run(self):
                await asyncio.sleep(0.05)
                self._http_server = object()
                self.lumitron.host = "192.0.2.50"
                self.lumitron.pong = Pong(1, "p", 21, 32, 1)
                await self._stop_event.wait()

            async def open_image(self, data):
                opened.append(data)
                self._stop_event.set()
                return 200, {"ok": True}

        dt = desktop_app.DaemonThread(StubDaemon)
        self.assertTrue(dt.start())
        try:
            fut = desktop_app.schedule_open_path(dt, "/tmp/test.png", timeout_s=2.0)
            fut.result(timeout=3.0)
            self.assertEqual(opened, [{"path": "/tmp/test.png", "notify": True}])
        finally:
            dt.request_stop()
            dt.join(5)


if __name__ == "__main__":
    unittest.main()
