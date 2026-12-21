"""`lumitron share`: the daemon route, the CLI parser and the lumitron:// handler entry."""

import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lumitron_host import image_cmd, oslayer, share_cmd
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
        a = p.parse_args(["share", "open", "--", "lumitron://p/abc"])
        self.assertEqual((a.share_cmd, a.uri), ("open", "lumitron://p/abc"))
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            p.parse_args(["share", "encode", "x.png", "--size", "99x2"])

    def test_windows_installer_registers_double_dash_handler(self):
        iss = Path(__file__).resolve().parents[1] / "packaging" / "windows" / "lumitron.iss"
        self.assertIn('"{app}\\Lumitron.exe"" share open -- ""%1"""', iss.read_text(encoding="utf-8"))

    def test_open_runs_notify_on_success_and_failure(self):
        p = build_parser()
        args = p.parse_args(["share", "open", "--", "lumitron://p/-abc"])
        for ok, msg, want_rc in ((True, "Showing a 21x32 picture on the panel.", 0),
                                 (False, "No Lumitron panel found on the LAN.", 1)):
            with mock.patch("lumitron_host.share_cmd.send_text", new=mock.AsyncMock(return_value=(ok, msg))), \
                    mock.patch("lumitron_host.share_cmd._notify") as notify, \
                    mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                rc = share_cmd.run(None, args)
            self.assertEqual(rc, want_rc)
            notify.assert_called_once_with("Lumitron", msg)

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


class NotifyRouting(unittest.TestCase):
    def _fake_windows_layer(self, notify_rv=True, notify_exc=None, prepare_exc=None):
        notifier = mock.Mock()
        if notify_exc is not None:
            notifier.notify = mock.AsyncMock(side_effect=notify_exc)
        else:
            notifier.notify = mock.AsyncMock(return_value=notify_rv)
        layer = mock.Mock()
        layer.name = "windows"
        layer.prepare_app = mock.Mock(side_effect=prepare_exc)
        layer.notifier = mock.Mock(return_value=notifier)
        return layer, notifier

    def test_linux_uses_notify_send(self):
        layer = mock.Mock()
        layer.name = "linux"
        with mock.patch.object(oslayer, "current", return_value=layer), \
                mock.patch("shutil.which", return_value="/usr/bin/notify-send"), \
                mock.patch("subprocess.run") as run_mock:
            share_cmd._notify("Lumitron", "Showing picture")
        run_mock.assert_called_once_with(
            ["/usr/bin/notify-send", "--app-name=Lumitron", "--", "Lumitron", "Showing picture"],
            check=False,
            timeout=5,
        )
        layer.notifier.assert_not_called()

    def test_linux_missing_or_failing_notify_send_never_raises(self):
        layer = mock.Mock()
        layer.name = "linux"
        with mock.patch.object(oslayer, "current", return_value=layer), \
                mock.patch("shutil.which", return_value=None), \
                mock.patch("subprocess.run") as run_mock:
            share_cmd._notify("Lumitron", "Hello")
        run_mock.assert_not_called()
        for exc in (OSError("boom"), subprocess.TimeoutExpired("notify-send", 5)):
            with mock.patch.object(oslayer, "current", return_value=layer), \
                    mock.patch("shutil.which", return_value="/usr/bin/notify-send"), \
                    mock.patch("subprocess.run", side_effect=exc):
                share_cmd._notify("Lumitron", "Hello")

    def test_windows_prepares_layer_and_calls_oslayer_notifier(self):
        layer, notifier = self._fake_windows_layer()
        with mock.patch.object(oslayer, "current", return_value=layer), \
                mock.patch("subprocess.run") as run_mock:
            share_cmd._notify("Lumitron", "Showing picture")
        layer.prepare_app.assert_called_once_with()
        layer.notifier.assert_called_once_with()
        notifier.notify.assert_awaited_once_with("Lumitron", "Showing picture")
        run_mock.assert_not_called()

    def test_windows_notify_never_raises_when_unavailable(self):
        layer, notifier = self._fake_windows_layer(prepare_exc=RuntimeError("no reg"))
        with mock.patch.object(oslayer, "current", return_value=layer):
            share_cmd._notify("Lumitron", "Still tries toast")
        notifier.notify.assert_awaited_once_with("Lumitron", "Still tries toast")

        for kwargs in ({"notify_rv": False}, {"notify_exc": RuntimeError("no winrt")}):
            layer, _ = self._fake_windows_layer(**kwargs)
            with mock.patch.object(oslayer, "current", return_value=layer):
                share_cmd._notify("Lumitron", "Unavailable")

        broken_layer = mock.Mock()
        broken_layer.name = "windows"
        broken_layer.prepare_app = mock.Mock()
        broken_layer.notifier = mock.Mock(side_effect=RuntimeError("broken"))
        with mock.patch.object(oslayer, "current", return_value=broken_layer):
            share_cmd._notify("Lumitron", "Broken notifier")

        with mock.patch.object(oslayer, "current", side_effect=RuntimeError("broken layer")):
            share_cmd._notify("Lumitron", "Broken layer")

    def test_windows_notify_works_when_event_loop_is_running(self):
        layer, notifier = self._fake_windows_layer()

        async def run_in_loop():
            share_cmd._notify("Lumitron", "From async caller")

        with mock.patch.object(oslayer, "current", return_value=layer):
            asyncio.run(run_in_loop())
        layer.prepare_app.assert_called_once_with()
        notifier.notify.assert_awaited_once_with("Lumitron", "From async caller")

    def test_image_open_daemon_down_routes_through_windows_notifier(self):
        layer, notifier = self._fake_windows_layer()
        with mock.patch.object(oslayer, "current", return_value=layer), \
                mock.patch("lumitron_host.image_cmd._call", return_value=None), \
                mock.patch("sys.stderr"):
            rc = image_cmd.open_file(None, "pic.png", notify=True)
            rc_quiet = image_cmd.open_file(None, "pic.png", notify=False)
        self.assertEqual((rc, rc_quiet), (1, 1))
        layer.prepare_app.assert_called_once_with()
        notifier.notify.assert_awaited_once_with("Lumitron", "Lumitron daemon is not running.")


if __name__ == "__main__":
    unittest.main()
