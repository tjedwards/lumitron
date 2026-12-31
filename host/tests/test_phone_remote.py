"""Tests for phone remote support: QR encoder, two-way config sync, phone-qr API + CSRF, and CLI."""

from __future__ import annotations

import asyncio
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from lumitron_host import cli
from lumitron_host.config import AppConfig
from lumitron_host.daemon import LGC6Daemon
from lumitron_host.lumitron import LumitronController
from lumitron_host.lumitron_config import (
    ConfigStore,
    load_lumitron_file,
    merge_panel_config,
)
from lumitron_host.lumitron_rules import Inputs
from lumitron_host.lumitron_state import panel_mdns_hostname
from lumitron_host.qrcode_svg import qr_ascii, qr_data_uri, qr_matrix, qr_svg


class QrCodeTests(unittest.TestCase):
    def test_finder_and_timing_patterns_valid(self) -> None:
        url = "http://lumitron-e5f6.local/#t=AbCdEf0123456789_-xyz9876543210"
        m = qr_matrix(url)
        n = len(m)
        self.assertGreaterEqual(n, 29)
        self.assertEqual(n % 4, 1)
        # Top-left 7x7 finder outer border is dark, inner 3x3 is dark
        for i in range(7):
            self.assertTrue(m[0][i] and m[6][i] and m[i][0] and m[i][6])
        for r in range(2, 5):
            for c in range(2, 5):
                self.assertTrue(m[r][c])
        # Timing patterns alternate dark/light starting dark at index 8
        for i in range(8, n - 8):
            self.assertEqual(m[6][i], (i % 2) == 0)
            self.assertEqual(m[i][6], (i % 2) == 0)

    def test_svg_data_uri_and_ascii(self) -> None:
        svg = qr_svg("http://lumitron-a1b2.local/")
        self.assertTrue(svg.startswith("<svg ") and "</svg>" in svg)
        uri = qr_data_uri("http://lumitron-a1b2.local/")
        self.assertTrue(uri.startswith("data:image/svg+xml;base64,"))
        art = qr_ascii("http://lumitron-a1b2.local/")
        self.assertTrue(any(ch in art for ch in ("█", "▀", "▄")))

    def test_long_payload_and_limit(self) -> None:
        # 200-byte payload selects version >= 8 (including version info bits)
        m = qr_matrix("http://lumitron-a1b2.local/#t=" + "a" * 170)
        self.assertGreaterEqual(len(m), 49)
        with self.assertRaises(ValueError):
            qr_matrix("x" * 300)


class MergePanelConfigTests(unittest.TestCase):
    def test_merge_preserves_host_only_keys_and_marquee_secrets(self) -> None:
        host_doc = {
            "version": 1,
            "pc": {"host": "auto", "device_id": "a1b2c3d4e5f6", "token": "super-secret"},
            "selection": {"scene": "fire"},
            "brightness": {"standard": 1.0, "hdr": 1.0},
            "scenes": {
                "marquee": {
                    "params": {
                        "location": "Austin, TX",
                        "feed_url": "https://private.example/rss",
                        "speed": 1.0,
                    }
                }
            },
        }
        panel_doc = {
            "selection": {"scene": "matrix"},
            "brightness": {"standard": 0.65, "hdr": 0.8},
            "status_led": {"level": 0.1},
            "status_led_level": 0.1,
            "scenes": {
                "marquee": {"params": {"speed": 1.5, "feed_url": "https://panel.example/rss"}},
                "fire": {"params": {"palette": "campfire"}},
            },
        }
        merged = merge_panel_config(host_doc, panel_doc)
        self.assertEqual(merged["selection"]["scene"], "matrix")
        self.assertEqual(merged["brightness"]["standard"], 0.65)
        self.assertEqual(merged["pc"]["token"], "super-secret")
        self.assertEqual(merged["version"], 1)
        self.assertNotIn("status_led_level", merged)
        self.assertEqual(merged["scenes"]["marquee"]["params"]["location"], "Austin, TX")
        self.assertEqual(merged["scenes"]["marquee"]["params"]["feed_url"], "https://panel.example/rss")
        self.assertEqual(merged["scenes"]["marquee"]["params"]["speed"], 1.5)
        self.assertEqual(merged["scenes"]["fire"]["params"]["palette"], "campfire")


class TwoWayConfigSyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_pulls_panel_config_when_only_panel_changed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "lumitron.json"
            state_path = Path(td) / "state.json"
            initial = {
                "pc": {"device_id": "a1b2c3d4e5f6", "token": "tok12345678901234"},
                "selection": {"scene": "fire"},
                "brightness": {"standard": 1.0, "hdr": 1.0},
                "scenes": {"marquee": {"params": {"location": "Denver"}}},
            }
            ConfigStore(cfg_path).write(initial)
            ctrl = LumitronController(lambda: Inputs(), config_path=cfg_path, state_path=state_path)
            ctrl.host = "192.0.2.50"
            ctrl.panel = {"device_id": "a1b2c3d4e5f6", "config_hash": "22222222", "scene": "matrix"}
            # Pretend we previously pushed our current file sha and panel had hash 11111111
            ctrl.cache["pushed"] = {"a1b2c3d4e5f6": {"sha": ctrl.file.sha, "hash": "11111111"}}

            pushed: list[bytes] = []

            async def fake_get_config(host: str) -> dict:
                return {
                    "ok": True,
                    "v": 1,
                    "hash": "22222222",
                    "config": {
                        "selection": {"scene": "matrix"},
                        "brightness": {"standard": 0.5, "hdr": 1.0},
                    },
                }

            async def fake_push_config(host: str, body: bytes) -> dict:
                pushed.append(body)
                return {"ok": True, "hash": "33333333"}

            ctrl.client.get_config = fake_get_config  # type: ignore[method-assign]
            ctrl.client.push_config = fake_push_config  # type: ignore[method-assign]

            await ctrl._maybe_push("192.0.2.50", 100.0)

            self.assertEqual(pushed, [])
            self.assertEqual(ctrl.file.selection, "matrix")
            self.assertFalse(ctrl._push_due())
            saved = ConfigStore(cfg_path).load()["config"]
            self.assertEqual(saved["selection"]["scene"], "matrix")
            self.assertEqual(saved["pc"]["token"], "tok12345678901234")
            self.assertEqual(saved["scenes"]["marquee"]["params"]["location"], "Denver")

    async def test_falls_back_to_push_when_panel_lacks_get_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "lumitron.json"
            state_path = Path(td) / "state.json"
            ConfigStore(cfg_path).write({"pc": {"device_id": "a1b2c3d4e5f6"}, "selection": {"scene": "fire"}})
            ctrl = LumitronController(lambda: Inputs(), config_path=cfg_path, state_path=state_path)
            ctrl.host = "192.0.2.50"
            ctrl.panel = {"device_id": "a1b2c3d4e5f6", "config_hash": "22222222", "scene": "fire"}
            ctrl.cache["pushed"] = {"a1b2c3d4e5f6": {"sha": ctrl.file.sha, "hash": "11111111"}}
            ctrl.caps["check_config"] = False

            pushed: list[bytes] = []

            async def fake_get_config(host: str) -> dict:
                return {"ok": False, "v": 1, "error": "unknown cmd"}

            async def fake_push_config(host: str, body: bytes) -> dict:
                pushed.append(body)
                return {"ok": True, "hash": "33333333"}

            ctrl.client.get_config = fake_get_config  # type: ignore[method-assign]
            ctrl.client.push_config = fake_push_config  # type: ignore[method-assign]

            await ctrl._maybe_push("192.0.2.50", 100.0)
            self.assertEqual(len(pushed), 1)
            self.assertIs(ctrl.caps["get_config"], False)


class PhoneQrEndpointAndCliTests(unittest.IsolatedAsyncioTestCase):
    async def test_phone_qr_endpoint_is_csrf_guarded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "lumitron.json"
            state_path = Path(td) / "state.json"
            ConfigStore(cfg_path).write({
                "pc": {"device_id": "a1b2c3d4e5f6", "token": "my-lan-token-1234"},
                "selection": {"scene": "fire"},
            })
            ctrl = LumitronController(lambda: Inputs(), config_path=cfg_path, state_path=state_path)
            ctrl.host = "192.168.1.42"
            ctrl.panel = {"device_id": "a1b2c3d4e5f6"}

            d = LGC6Daemon.__new__(LGC6Daemon)
            d.cfg = AppConfig()
            d.lumitron = ctrl
            server = await asyncio.start_server(d._handle_http_client, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]

            async def req(headers: str = "") -> tuple[int, str]:
                r, w = await asyncio.open_connection("127.0.0.1", port)
                w.write(f"GET /lumitron/phone-qr HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n{headers}\r\n".encode())
                await w.drain()
                raw = await r.read()
                w.close()
                head, _, body = raw.partition(b"\r\n\r\n")
                return int(head.split()[1]), body.decode("utf-8")

            try:
                # Without X-Lumitron or with Origin -> 403 (never leak token to browser pages)
                self.assertEqual((await req())[0], 403)
                self.assertEqual((await req("X-Lumitron: manager\r\nOrigin: https://evil.example\r\n"))[0], 403)
                code, body = await req("X-Lumitron: manager\r\n")
                self.assertEqual(code, 200)
                data = json.loads(body)
                self.assertTrue(data["ok"])
                self.assertEqual(data["hostname"], "lumitron-e5f6.local")
                self.assertEqual(data["url"], "http://lumitron-e5f6.local/#t=my-lan-token-1234")
                self.assertEqual(data["ip_url"], "http://192.168.1.42/#t=my-lan-token-1234")
                self.assertTrue(data["svg_data_uri"].startswith("data:image/svg+xml;base64,"))
            finally:
                server.close()
                await server.wait_closed()

    def test_mdns_hostname_helper(self) -> None:
        self.assertEqual(panel_mdns_hostname("a1b2c3d4e5f6"), "lumitron-e5f6.local")
        self.assertIsNone(panel_mdns_hostname(None))
        self.assertIsNone(panel_mdns_hostname("ab"))

    def test_cli_phone_prints_url_and_qr(self) -> None:
        cfg = types.SimpleNamespace(corner=types.SimpleNamespace(http_port=49152))
        payload = json.dumps({
            "ok": True,
            "hostname": "lumitron-e5f6.local",
            "ip": "192.168.1.42",
            "has_token": True,
            "display_url": "http://lumitron-e5f6.local/",
            "display_ip_url": "http://192.168.1.42/",
            "url": "http://lumitron-e5f6.local/#t=tok123",
            "ip_url": "http://192.168.1.42/#t=tok123",
        }).encode("utf-8")

        class _Resp:
            def read(self) -> bytes:
                return payload

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        out: list[str] = []
        with mock.patch("urllib.request.urlopen", return_value=_Resp()) as m_open, \
                mock.patch("builtins.print", side_effect=lambda *a, **kw: out.append(" ".join(str(x) for x in a))):
            rc = cli._run_phone(cfg, use_ip=False, show_qr=True)
        self.assertEqual(rc, 0)
        req = m_open.call_args[0][0]
        self.assertEqual(req.get_header("X-lumitron"), "cli")
        text = "\n".join(out)
        self.assertIn("http://lumitron-e5f6.local/", text)
        self.assertIn("█", text)


if __name__ == "__main__":
    unittest.main()
