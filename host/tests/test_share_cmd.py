"""`lumitron share`: the daemon route, the CLI parser and the lumitron:// handler entry."""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lumitron_host import share_cmd
from lumitron_host import sharecode as sc
from lumitron_host.cli import build_parser
from lumitron_host.lumitron_client import Pong

VECTORS = Path(__file__).resolve().parents[2] / "protocol" / "fixtures" / "sharecode" / "vectors.json"


class FakeCtl:
    def __init__(self, host="10.0.0.9", pong=Pong(21, 32, 1, "abc", 1), reply=None):
        self.host, self.pong = host, pong
        self.reply = reply or {"ok": True, "play_s": 3.2, "v": 1}
        self.sent = []
        self.keeper = type("K", (), {"sent": {}})()
        self._want_lease = None

        ctl = self

        class Client:
            async def tcp_command(self, host, cmd, body=None, timeout=5.0, limit=1 << 18, extra=None):
                ctl.sent.append((host, cmd, body, extra))
                return ctl.reply

        self.client = Client()

    async def _tcp_call(self, fn):
        return await fn()


class HttpShare(unittest.TestCase):
    def setUp(self):
        v = json.loads(VECTORS.read_text())
        self.c31 = next(c for c in v["fit"] if c["name"] == "21x31_on_21x32_darkest")["text"]

    def test_ok(self):
        ctl = FakeCtl()
        code, body = asyncio.run(share_cmd.http_share(ctl, {"code": sc.link(self.c31)}))
        self.assertEqual((code, body["w"], body["h"], body["frames"], body["play_s"]), (200, 21, 32, 2, 3.2))
        host, cmd, wire, extra = ctl.sent[0]
        self.assertEqual((host, cmd, extra), ("10.0.0.9", "show_picture", {"fmt": 1}))
        self.assertEqual((wire[0], wire[1]), (21, 32))

    def test_errors(self):
        for data, want in (({}, 400), ({"code": 5}, 400), ({"code": "@@@"}, 400)):
            self.assertEqual(asyncio.run(share_cmd.http_share(FakeCtl(), data))[0], want, data)
        self.assertEqual(asyncio.run(share_cmd.http_share(FakeCtl(host=None), {"code": self.c31}))[0], 503)
        small = FakeCtl(pong=Pong(11, 15, 1, "abc", 1))
        code, body = asyncio.run(share_cmd.http_share(small, {"code": self.c31}))
        self.assertEqual(code, 400)
        self.assertIn("21x31", body["error"])
        self.assertEqual(small.sent, [])
        refused = FakeCtl(reply={"ok": False, "error": "bad palette", "v": 1})
        self.assertEqual(asyncio.run(share_cmd.http_share(refused, {"code": self.c31})), (502, {"error": "bad palette"}))

    def test_link_errors_are_502(self):
        from lumitron_host.lumitron_client import LumitronError
        for exc in (LumitronError("no reply to show_picture"), OSError("unreachable"), asyncio.TimeoutError()):
            ctl = FakeCtl()

            async def boom(fn, exc=exc):
                raise exc
            ctl._tcp_call = boom
            self.assertEqual(asyncio.run(share_cmd.http_share(ctl, {"code": self.c31}))[0], 502, exc)

    def test_daemon_lease_wins(self):
        """Screen mirror or lock/idle blank: the picture is refused, the panel is not woken."""
        ctl = FakeCtl()
        ctl.keeper.sent["scene"] = ("blank", 0.0)
        self.assertEqual(asyncio.run(share_cmd.http_share(ctl, {"code": self.c31}))[0], 409)
        ctl = FakeCtl()
        ctl._want_lease = "screen"
        self.assertEqual(asyncio.run(share_cmd.http_share(ctl, {"code": self.c31}))[0], 409)
        self.assertEqual(ctl.sent, [])


class Cli(unittest.TestCase):
    def test_parser(self):
        p = build_parser()
        a = p.parse_args(["share", "encode", "x.png", "--size", "21x32", "--loops", "2", "--app"])
        self.assertEqual((a.share_cmd, a.size, a.loops, a.app), ("encode", (21, 32), 2, True))
        a = p.parse_args(["share", "send", "abc", "def"])
        self.assertEqual(a.code, ["abc", "def"])
        a = p.parse_args(["share", "open", "--", "lumitron://p/-abc"])   # data may start with '-'
        self.assertEqual(a.uri, "lumitron://p/-abc")
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            p.parse_args(["share", "encode", "x.png", "--size", "99x2"])

    @unittest.skipIf(sys.platform == "win32", "XDG .desktop handler (Linux); POSIX paths")
    def test_handler_entry(self):
        with tempfile.TemporaryDirectory() as td, mock.patch("shutil.which", return_value=None):
            msg = share_cmd.register_handler(Path(td), Path("/home/u/.local/bin/lumitron"))
            text = (Path(td) / share_cmd.HANDLER_DESKTOP).read_text()
        self.assertIn("xdg-mime not found", msg)
        self.assertIn("Exec=/home/u/.local/bin/lumitron share open -- %u\n", text)
        self.assertIn("MimeType=x-scheme-handler/lumitron;\n", text)
        spaced = share_cmd.handler_desktop_entry(Path('/home/a b/bin/lumi"tron'))
        # Exec quoting gives \" , then the .desktop string escape doubles the backslash
        self.assertIn('Exec="/home/a b/bin/lumi\\\\"tron" share open -- %u\n', spaced)
        self.assertEqual(share_cmd._exec_arg("/opt/100%/lumitron"), "/opt/100%%/lumitron")
        self.assertEqual(share_cmd._exec_arg("/a b/x\\y"), '"/a b/x\\\\\\\\y"')
        with self.assertRaises(ValueError):
            share_cmd._exec_arg("/a\nb")

    def test_send_text_rejects_bad_code_before_any_io(self):
        with mock.patch("lumitron_host.cli._daemon_lumitron") as d:
            ok, msg = asyncio.run(share_cmd.send_text(None, "not a code!"))
        self.assertFalse(ok)
        self.assertIn("Not a valid share code", msg)
        d.assert_not_called()


if __name__ == "__main__":
    unittest.main()
