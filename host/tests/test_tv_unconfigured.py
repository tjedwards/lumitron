"""No TV configured (empty [tv] ip/mac, the default since the secrets scrub): TV paths are skipped."""

import asyncio
import unittest
from unittest import mock

from lumitron_host.config import AppConfig, TVConfig
from lumitron_host.webos import WebOSClient, WebOSError, send_wol, wake_and_wait


class TvUnconfiguredTests(unittest.TestCase):
    def test_defaults_have_no_personal_values(self):
        tv = TVConfig()
        self.assertEqual((tv.ip, tv.mac, tv.wol_broadcast), ("", "", "255.255.255.255"))
        self.assertFalse(tv.configured)
        self.assertFalse(TVConfig(ip="   ").configured)
        self.assertTrue(TVConfig(ip="192.0.2.98").configured)

    def test_send_wol_skips_empty_or_blank_mac(self):
        with mock.patch("socket.socket") as sock:
            send_wol("")
            send_wol("   ")
            sock.assert_not_called()

    def test_wake_and_wait_returns_false_without_tv(self):
        with mock.patch("lumitron_host.webos.send_wol") as wol:
            self.assertFalse(asyncio.run(wake_and_wait(TVConfig(), max_wait_s=5.0)))
            wol.assert_not_called()

    def test_connect_refuses_without_tv(self):
        client = WebOSClient(TVConfig(), AppConfig().client_key_path)
        with self.assertRaises(WebOSError):
            asyncio.run(client.connect(allow_pairing=True))


if __name__ == "__main__":
    unittest.main()
