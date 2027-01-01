"""CSRF guard on the daemon's local HTTP server: writes require X-Lumitron and reject Origin; reads stay open."""

from __future__ import annotations

import asyncio
import json
import types
import unittest
from pathlib import Path
from unittest import mock

from lumitron_host import cli
from lumitron_host.config import AppConfig
from lumitron_host.daemon import LGC6Daemon
from lumitron_host.displays import Capability
from lumitron_host.oslayer.windows.hotcorner import http_notify


class _FakeDisplayMgr:
    def __init__(self) -> None:
        self.is_dimmed = False
        self.dim_percent = 30
        self.normal_pct = 80
        self.calls: list[tuple] = []

    async def set_dim_percent(self, val: int) -> None:
        self.dim_percent = val
        self.calls.append(("set_dim_percent", val))

    async def restore(self) -> None:
        self.is_dimmed = False
        self.calls.append(("restore",))

    async def get_enabled_outputs(self) -> list:
        return []

    async def get_display_info(self) -> dict:
        return {}


class _FakeDisplay:
    name = "fake"
    capabilities = frozenset({Capability.VOLUME, Capability.STANDBY})

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def has(self, cap: Capability) -> bool:
        return cap in (Capability.VOLUME, Capability.STANDBY)

    async def set_volume(self, level: int, timeout_s: float = 2.0) -> None:
        self.calls.append(("set_volume", level))

    async def set_mute(self, muted: bool, timeout_s: float = 2.0) -> None:
        self.calls.append(("set_mute", muted))


class _FakeAudioMgr:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def set_default_sink(self, sink: str) -> None:
        self.calls.append(("select", sink))

    async def set_all_sinks_mute(self, muted: bool) -> None:
        self.calls.append(("mute", muted))


class _FakeBtMgr:
    def __init__(self) -> None:
        self.enabled = False
        self.calls: list[bool] = []

    async def get_state(self) -> dict:
        return {"available": True, "enabled": self.enabled}

    async def set_enabled(self, want: bool) -> dict:
        self.enabled = want
        self.calls.append(want)
        return {"available": True, "enabled": self.enabled}


class _FakeMouseTracker:
    def __init__(self) -> None:
        self.enabled = False
        self.calls: list[bool] = []

    def get_state(self) -> dict:
        return {"enabled": self.enabled}

    async def set_enabled(self, want: bool) -> dict:
        self.enabled = want
        self.calls.append(want)
        return {"enabled": self.enabled}


class _FakeScreenMirror:
    def __init__(self) -> None:
        self.state = "off"
        self.calls: list[str] = []

    def get_state(self) -> dict:
        return {"state": self.state}

    async def stop(self) -> dict:
        self.calls.append("stop")
        self.state = "off"
        return self.get_state()

    def take_save_flag(self) -> bool:
        return False


class _FakeLumitron:
    def __init__(self) -> None:
        self.scene = "forest"
        self.dim: float | None = None
        self.calls: list[tuple] = []

    def get_state(self) -> dict:
        return {"selection": self.scene, "dim": self.dim}

    def catalog_view(self) -> dict:
        return {"scenes": [{"name": "forest"}, {"name": "fire"}], "source": "panel"}

    async def select_scene(self, scene: str) -> dict:
        self.scene = scene
        self.calls.append(("select", scene))
        return self.get_state()

    async def settings_put(self, patch: dict) -> tuple[int, dict]:
        self.calls.append(("settings", patch))
        return 200, {"ok": True, "settings": patch}

    async def clock_put(self, patch: dict) -> tuple[int, dict]:
        self.calls.append(("clock", patch))
        return 200, self.get_state()

    def set_manual_dim(self, level: float, for_s: float | None) -> None:
        self.dim = level
        self.calls.append(("dim", level, for_s))

    def clear_manual_dim(self) -> None:
        self.dim = None
        self.calls.append(("clear_dim",))

    def force_push(self) -> None:
        self.calls.append(("push",))


class LocalApiCsrfGuard(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        d = LGC6Daemon.__new__(LGC6Daemon)
        d.cfg = AppConfig()
        d.cfg.save = lambda: None  # type: ignore[method-assign]
        d._stop_event = asyncio.Event()
        d.display_mgr = _FakeDisplayMgr()
        d.display = _FakeDisplay()
        d.audio_mgr = _FakeAudioMgr()
        d.bt_mgr = _FakeBtMgr()
        d.mouse_tracker = _FakeMouseTracker()
        d.screen_mirror = _FakeScreenMirror()
        d.lumitron = _FakeLumitron()
        d.corner_parked = False
        d.popup_held = False
        d._popup_hold_seq = -1.0
        d._popup_hide_task = None
        d._oled_black_active = False
        d.tv_volume = None
        d.tv_muted = None
        d.screen_locked = False
        d.panel_off_by_daemon = False
        d.panel_off_reason = None
        d.tv_connected = False
        d.current_app_id = ""
        d.away_since = None
        d.parked_since = None
        d.idle_active = False
        d.os = types.SimpleNamespace(
            name="linux",
            caps=types.SimpleNamespace(desktop_dim=False, _asdict=lambda: {"desktop_dim": False}),
        )
        d.events: list[str] = []

        async def _rec(name: str) -> None:
            d.events.append(name)

        d._on_corner_park = lambda: _rec("park")
        d._on_corner_unpark = lambda: _rec("unpark")
        d._on_corner_standby = lambda: _rec("corner-standby")
        d._power_off_tv = lambda reason: _rec(f"tv-standby:{reason}")
        d._schedule_popup_hide = lambda delay_s=1.2: d.events.append("hide")

        async def _get_audio() -> dict:
            return {"default_sink": "s1", "default_muted": False, "sinks": []}

        async def _upd_audio(payload: dict) -> dict:
            d.events.append("audio-config")
            return await _get_audio()

        async def _alert(msg: str, wake: bool = False) -> dict:
            d.events.append(f"alert:{msg}:{wake}")
            return {"ok": True, "presence": "present", "channels": ["desktop"]}

        async def _set_corner(choice: str, save: bool = True) -> bool:
            d.events.append(f"corner:{choice}")
            return d.cfg.corner.set_choice(choice)

        async def _restart_panel() -> bool:
            d.events.append("panel-restart")
            return True

        async def _hard_restart_panel() -> bool:
            d.events.append("panel-hard-restart")
            return True

        d._get_audio_state = _get_audio
        d._update_audio_config = _upd_audio
        d._send_smart_alert = _alert
        d.set_corner_choice = _set_corner
        d.restart_service = lambda: (d.events.append("restart"), None)[1]
        d.restart_panel_usb = _restart_panel
        d.hard_restart_panel_usb = _hard_restart_panel

        self.d = d
        self.server = await asyncio.start_server(d._handle_http_client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self) -> None:
        self.server.close()
        await self.server.wait_closed()

    async def http(
        self, method: str, path: str, body: object = None, headers: str = ""
    ) -> tuple[int, str]:
        data = b"" if body is None else json.dumps(body).encode("utf-8")
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write(
            f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
            f"{headers}Content-Length: {len(data)}\r\n\r\n".encode("utf-8")
            + data
        )
        await writer.drain()
        resp = await reader.read()
        writer.close()
        head, _, payload = resp.partition(b"\r\n\r\n")
        return int(head.split()[1]), payload.decode("utf-8", errors="ignore")

    async def test_post_put_delete_require_header_and_reject_origin(self) -> None:
        writes = [
            ("POST", "/lumitron/select", {"scene": "fire"}),
            ("PUT", "/lumitron/settings", {"brightness": {"hdr": 0.5}}),
            ("PUT", "/lumitron/overlay/clock", {"layout": "row"}),
            ("POST", "/lumitron/dim", {"level": 0.4}),
            ("DELETE", "/lumitron/dim", None),
            ("POST", "/screen", {"action": "stop"}),
            ("POST", "/mouse", {"enabled": True}),
            ("POST", "/bluetooth", {"enabled": True}),
            ("POST", "/lumitron", {"action": "push"}),
        ]
        for method, path, body in writes:
            with self.subTest(case="no_header", method=method, path=path):
                code, _ = await self.http(method, path, body)
                self.assertEqual(code, 403)
            with self.subTest(case="blank_header", method=method, path=path):
                code, _ = await self.http(method, path, body, "X-Lumitron:   \r\n")
                self.assertEqual(code, 403)
            with self.subTest(case="origin_header", method=method, path=path):
                code, _ = await self.http(
                    method, path, body, "X-Lumitron: manager\r\nOrigin: http://evil.example\r\n"
                )
                self.assertEqual(code, 403)
            with self.subTest(case="origin_null", method=method, path=path):
                code, _ = await self.http(
                    method, path, body, "X-Lumitron: manager\r\nOrigin: null\r\n"
                )
                self.assertEqual(code, 403)

        self.assertEqual(self.d.lumitron.calls, [])
        self.assertEqual(self.d.mouse_tracker.calls, [])
        self.assertEqual(self.d.bt_mgr.calls, [])
        self.assertEqual(self.d.screen_mirror.calls, [])

        for method, path, body in writes:
            with self.subTest(case="allowed", method=method, path=path):
                code, _ = await self.http(method, path, body, "X-Lumitron: manager\r\n")
                self.assertEqual(code, 200)

        self.assertEqual(self.d.lumitron.scene, "fire")
        self.assertEqual(self.d.mouse_tracker.calls, [True])
        self.assertEqual(self.d.bt_mgr.calls, [True])
        self.assertEqual(self.d.screen_mirror.calls, ["stop"])

    async def test_options_cors_preflight_is_rejected(self) -> None:
        code, _ = await self.http(
            "OPTIONS",
            "/lumitron/select",
            headers="Origin: http://evil.example\r\nAccess-Control-Request-Headers: X-Lumitron\r\n",
        )
        self.assertEqual(code, 403)

    async def test_exact_header_routes_still_enforce_values_and_reject_origin(self) -> None:
        for path, want, ok_code in (
            ("/restart", "restart", 200),
            ("/panel-restart", "panel-restart", 202),
            ("/panel-hard-restart", "panel-hard-restart", 202),
        ):
            self.assertEqual((await self.http("POST", path))[0], 403)
            self.assertEqual((await self.http("POST", path, headers="X-Lumitron: manager\r\n"))[0], 403)
            self.assertEqual(
                (await self.http("POST", path, headers=f"X-Lumitron: {want}\r\nOrigin: https://evil.example\r\n"))[0],
                403,
            )
            self.assertEqual((await self.http("POST", path, headers=f"X-Lumitron: {want}\r\n"))[0], ok_code)
        await asyncio.sleep(0)
        self.assertIn("restart", self.d.events)
        self.assertIn("panel-restart", self.d.events)
        self.assertIn("panel-hard-restart", self.d.events)

    async def test_side_effecting_get_routes_require_header_and_reject_origin(self) -> None:
        paths = [
            "/park",
            "/unpark",
            "/corner-standby",
            "/popup-hold?hold=1&seq=1",
            "/preview-dim?active=0",
            "/config?dim_percent=25",
            "/config?corner=none",
            "/tv/volume?level=15",
            "/tv/mute?muted=1",
            "/tv/standby",
            "/audio/select?sink=s1",
            "/audio/mute",
            "/audio/config?sink=s1&selected=1",
            "/bluetooth?enabled=1",
            "/mouse?enabled=1",
            "/screen?action=stop",
            "/lumitron?action=push",
            "/alert?message=hi",
        ]
        for path in paths:
            with self.subTest(case="no_header", path=path):
                code, _ = await self.http("GET", path)
                self.assertEqual(code, 403)
            with self.subTest(case="origin", path=path):
                code, _ = await self.http("GET", path, headers="X-Lumitron: hud\r\nOrigin: http://evil.example\r\n")
                self.assertEqual(code, 403)

        await asyncio.sleep(0)
        self.assertEqual(self.d.events, [])
        self.assertEqual(self.d.display.calls, [])
        self.assertEqual(self.d.audio_mgr.calls, [])
        self.assertFalse(self.d.popup_held)

        for path in paths:
            with self.subTest(case="allowed", path=path):
                code, _ = await self.http("GET", path, headers="X-Lumitron: hud\r\n")
                self.assertEqual(code, 200)

        await asyncio.sleep(0)
        self.assertTrue(self.d.popup_held)
        self.assertIn("park", self.d.events)
        self.assertIn("alert:hi:False", self.d.events)

    async def test_readonly_get_routes_stay_open_without_header(self) -> None:
        for path in (
            "/status",
            "/dim-state",
            "/config",
            "/audio/sinks",
            "/bluetooth",
            "/mouse",
            "/screen",
            "/lumitron",
            "/lumitron/state",
            "/lumitron/scenes",
        ):
            with self.subTest(path=path):
                code, _ = await self.http("GET", path)
                self.assertEqual(code, 200)


class ClientHeaderTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1] / "src" / "lumitron_host"

    def test_cli_write_helpers_send_x_lumitron(self) -> None:
        cfg = types.SimpleNamespace(corner=types.SimpleNamespace(http_port=49152))
        seen: list = []

        class _Resp:
            status = 200

            def __init__(self, body: bytes) -> None:
                self._body = body

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_open(req, timeout=None):
            seen.append(req)
            return _Resp(b'{"ok": true, "channels": [], "presence": "present", "state": "off", "enabled": true}')

        with mock.patch("urllib.request.urlopen", side_effect=fake_open), mock.patch("builtins.print"):
            cli._run_alert(cfg, "hello", wake=False)
            cli._run_screen(cfg, "toggle")
            cli._run_screen(cfg, "contrast", "+1")
            cli._run_mouse(cfg, "on")
            cli._run_mouse(cfg, "toggle")
            cli._daemon_lumitron_call(cfg, "POST", "/lumitron/select", {"scene": "fire"})

        self.assertEqual(len(seen), 6)
        for req in seen:
            self.assertEqual(req.get_header("X-lumitron"), "cli", req.full_url)

    def test_windows_hotcorner_http_notify_sends_x_lumitron(self) -> None:
        seen: list = []
        resp = mock.Mock()
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=None: seen.append(req) or resp):
            http_notify(49152)("park")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].full_url, "http://127.0.0.1:49152/park")
        self.assertEqual(seen[0].get_header("X-lumitron"), "hotcorner")

    def test_qml_clients_set_x_lumitron_header(self) -> None:
        store = (self.ROOT / "qml" / "lumitron" / "Store.qml").read_text(encoding="utf-8")
        hud = (self.ROOT / "qml" / "lumitron" / "CornerHud.qml").read_text(encoding="utf-8")
        sel = (self.ROOT / "qml" / "lumitron" / "ScreenSelector.qml").read_text(encoding="utf-8")
        kde = (self.ROOT / "oslayer" / "linux" / "kde.py").read_text(encoding="utf-8")
        self.assertIn('xhr.setRequestHeader("X-Lumitron", "manager")', store)
        self.assertEqual(hud.count('xhr.setRequestHeader("X-Lumitron", "hud")'), 2)
        self.assertIn('xhr.setRequestHeader("X-Lumitron", "screen-selector")', sel)
        self.assertIn('xhr.setRequestHeader("X-Lumitron", "kwin-corner")', kde)


if __name__ == "__main__":
    unittest.main()
