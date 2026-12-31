"""Tests for Monitor / TV configuration and live LG webOS pairing HTTP routes (/lumitron/display*)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lumitron_host.config import AppConfig
from lumitron_host.daemon import LGC6Daemon, _csrf_problem
from lumitron_host.displays import create_display


def _make_daemon(tmp: Path) -> LGC6Daemon:
    cfg = AppConfig()
    cfg.config_path = tmp / "config.toml"
    cfg.client_key_path = tmp / "client_key.json"
    d = LGC6Daemon.__new__(LGC6Daemon)
    d.cfg = cfg
    d.lumitron = mock.Mock()
    d.os = None
    d._stop_event = asyncio.Event()
    d._tv_conn_task = None
    d._tv = None
    d._os_display_mgr = SimpleNamespace(dim_percent=30)
    d.display = create_display(cfg, transport=d._send_tv_request)
    d.display_mgr = d._os_display_mgr
    d.tv_connected = False
    d.tv_power_on = False
    d.current_app_id = ""
    return d


class DisplayConfigApiTests(unittest.IsolatedAsyncioTestCase):
    def test_get_display_is_csrf_guarded(self) -> None:
        self.assertIsNotNone(_csrf_problem("GET", "/lumitron/display", {}, {}))
        self.assertIsNone(_csrf_problem("GET", "/lumitron/display", {}, {"x-lumitron": "manager"}))
        self.assertIsNotNone(
            _csrf_problem("GET", "/lumitron/display", {}, {"x-lumitron": "manager", "origin": "https://evil.test"})
        )

    async def test_get_and_put_display_config_saves_and_reloads(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = _make_daemon(Path(td))
            fake_monitors = [{"label": "HPN OMEN 27q", "connector": "DP-2", "selector": "model=OMEN 27q"}]

            with mock.patch.object(d, "_list_ddc_monitors", return_value=fake_monitors):
                code, body = await d._lumitron_http("GET", "/lumitron/display", b"")
            self.assertEqual(code, 200)
            self.assertEqual(body["active_backend"], "none")
            self.assertEqual(body["display"]["backend"], "auto")
            self.assertEqual(body["ddc_monitors"], fake_monitors)
            self.assertFalse(body["tv_paired"])

            # Invalid backend rejected
            code, err = await d._lumitron_http("PUT", "/lumitron/display", json.dumps({
                "display": {"backend": "bogus"},
            }).encode())
            self.assertEqual(code, 400)
            self.assertIn("backend", err["error"])

            # Valid update: set LG webOS TV IP/MAC + power options
            started_loop = asyncio.Event()

            async def fake_tv_loop() -> None:
                started_loop.set()
                await asyncio.sleep(10)

            with mock.patch.object(d, "_list_ddc_monitors", return_value=[]), \
                    mock.patch.object(d, "_tv_connection_loop", fake_tv_loop):
                code, body = await d._lumitron_http("PUT", "/lumitron/display", json.dumps({
                    "display": {"backend": "lg_webos"},
                    "tv": {"ip": "192.168.1.77", "mac": "AA:BB:CC:DD:EE:FF", "pc_input": "HDMI_2", "use_ssl": False},
                    "power": {"wake_on_boot": False, "idle_screen_off_s": 600},
                }).encode())
                self.assertEqual(code, 200)
                await asyncio.wait_for(started_loop.wait(), timeout=2.0)

            self.assertEqual(body["active_backend"], "lg_webos")
            self.assertEqual(body["tv"]["ip"], "192.168.1.77")
            self.assertEqual(body["tv"]["pc_input"], "HDMI_2")
            self.assertFalse(body["tv"]["use_ssl"])
            self.assertFalse(body["power"]["wake_on_boot"])
            self.assertEqual(body["power"]["idle_screen_off_s"], 600)

            # Persisted to config.toml
            reloaded = AppConfig.load(d.cfg.config_path)
            self.assertEqual(reloaded.display.backend, "lg_webos")
            self.assertEqual(reloaded.tv.ip, "192.168.1.77")
            self.assertEqual(reloaded.tv.mac, "AA:BB:CC:DD:EE:FF")
            self.assertEqual(reloaded.tv.pc_input, "HDMI_2")
            self.assertFalse(reloaded.tv.use_ssl)
            self.assertFalse(reloaded.power.wake_on_boot)
            self.assertEqual(reloaded.power.idle_screen_off_s, 600)

            if d._tv_conn_task is not None:
                d._tv_conn_task.cancel()
                try:
                    await d._tv_conn_task
                except asyncio.CancelledError:
                    pass

    async def test_pair_tv_detects_hdmi_saves_and_restarts_loop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = _make_daemon(Path(td))
            d.cfg.display.backend = "none"

            # Rejects empty IP
            code, _ = await d._lumitron_http("POST", "/lumitron/display/pair", b"{}")
            self.assertEqual(code, 400)

            class _FakeWebOS:
                def __init__(self, tv_cfg, key_path) -> None:
                    self.tv_cfg = tv_cfg
                    self.key_path = key_path

                async def connect(self, *, allow_pairing: bool = False, pairing_timeout_s: float = 60.0) -> None:
                    assert allow_pairing is True
                    self.key_path.write_text('{"client_key": "abc"}', encoding="utf-8")

                async def get_system_info(self) -> dict[str, str]:
                    return {"modelName": "OLED65C6P"}

                async def get_foreground_app(self) -> dict[str, str]:
                    return {"appId": "com.webos.app.hdmi2"}

                async def close(self) -> None:
                    pass

            loop_started = asyncio.Event()

            async def fake_tv_loop() -> None:
                loop_started.set()
                await asyncio.sleep(10)

            with mock.patch("lumitron_host.daemon.WebOSClient", _FakeWebOS), \
                    mock.patch.object(d, "_list_ddc_monitors", return_value=[]), \
                    mock.patch.object(d, "_tv_connection_loop", fake_tv_loop):
                code, body = await d._lumitron_http("POST", "/lumitron/display/pair", json.dumps({
                    "ip": "192.168.1.50",
                    "mac": "11:22:33:44:55:66",
                }).encode())
                self.assertEqual(code, 200)
                await asyncio.wait_for(loop_started.wait(), timeout=2.0)

            self.assertEqual(body["model"], "OLED65C6P")
            self.assertEqual(body["pc_input"], "HDMI_2")
            self.assertTrue(body["tv_paired"])
            self.assertEqual(body["active_backend"], "lg_webos")
            self.assertEqual(AppConfig.load(d.cfg.config_path).tv.pc_input, "HDMI_2")

            if d._tv_conn_task is not None:
                d._tv_conn_task.cancel()
                try:
                    await d._tv_conn_task
                except asyncio.CancelledError:
                    pass


if __name__ == "__main__":
    unittest.main()
