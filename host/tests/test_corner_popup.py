"""Corner HUD process handling and the Lumitron launcher install (no display needed)."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lumitron_host.cli import LUMITRON_DESKTOP, PROJECT_ROOT, _install_desktop_entry
from lumitron_host.daemon import LGC6Daemon, _drain_stderr

# Far more than a pipe buffer (64 KiB on Linux): without a reader the child blocks forever.
CHATTY = [sys.executable, "-c", "import sys\nfor _ in range(4000): sys.stderr.write('w' * 99 + '\\n')"]


class StderrDrain(unittest.IsolatedAsyncioTestCase):
    async def test_chatty_child_exits(self) -> None:
        proc = await asyncio.create_subprocess_exec(
            *CHATTY, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        task = asyncio.create_task(_drain_stderr(proc, "test"))
        self.assertEqual(await asyncio.wait_for(proc.wait(), 10), 0)
        await asyncio.wait_for(task, 5)

    async def test_line_over_the_stream_limit(self) -> None:
        # One 300 KB line: readline() would raise past the 64 KiB limit and stop draining.
        argv = [sys.executable, "-c", "import sys; sys.stderr.write('x' * 300000 + '\\n'); "
                "sys.stderr.write('y' * 300000)"]
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        task = asyncio.create_task(_drain_stderr(proc, "test"))
        self.assertEqual(await asyncio.wait_for(proc.wait(), 10), 0)
        await asyncio.wait_for(task, 5)

    async def test_corner_popup_stderr_is_drained(self) -> None:
        real_exec = asyncio.create_subprocess_exec
        launched: list[tuple[str, ...]] = []

        async def fake_exec(*argv: str, **kw: object) -> asyncio.subprocess.Process:
            launched.append(argv)
            return await real_exec(*CHATTY, **kw)  # same pipes the daemon asks for

        d = LGC6Daemon.__new__(LGC6Daemon)  # only the HUD spawn path: no D-Bus, no TV
        d.cfg = SimpleNamespace(corner=SimpleNamespace(show_popup=True, position="top-right", http_port=49153))
        d._popup_hide_task = None
        d._popup_proc = None
        d._popup_stderr_task = None
        d.popup_host = None
        d._popup_inproc = False
        with mock.patch("lumitron_host.daemon.asyncio.create_subprocess_exec", fake_exec), \
                mock.patch.dict("os.environ", {"LUMITRON_UI_HOST": "qml6"}):
            await d._show_corner_popup()
        self.assertEqual(launched[0][0], "qml6")
        self.assertTrue(launched[0][1].endswith("corner_popup.qml"))
        self.assertEqual(launched[0][2:], ("--", "--corner=top-right", "--port", "49153"))
        self.assertIsNotNone(d._popup_proc)
        self.assertEqual(await asyncio.wait_for(d._popup_proc.wait(), 10), 0)
        await asyncio.wait_for(d._popup_stderr_task, 5)


@unittest.skipUnless(sys.platform.startswith("linux"), "XDG .desktop launcher (Linux)")
class Launcher(unittest.TestCase):
    def test_desktop_entry_gets_an_absolute_exec(self) -> None:
        src = PROJECT_ROOT / LUMITRON_DESKTOP
        with tempfile.TemporaryDirectory() as tmp:
            dst = _install_desktop_entry(src, Path(tmp) / "applications", Path("/opt/x/bin/lumitron"))
            self.assertEqual(dst.name, "lumitron.desktop")
            lines = dst.read_text(encoding="utf-8").splitlines()
        self.assertIn("Exec=/opt/x/bin/lumitron lumitron ui %f", lines)
        self.assertIn("MimeType=image/png;", lines)
        self.assertIn("Name=Lumitron", lines)
        self.assertIn("Categories=Utility;", lines)
        self.assertEqual(len(lines), len(src.read_text(encoding="utf-8").splitlines()))

    def test_bundled_linux_assets_match_repo_copies(self) -> None:
        from lumitron_host import cli

        for name in (cli.SERVICE_NAME, cli.LUMITRON_DESKTOP):
            bundled = cli.LINUX_ASSETS_DIR / name
            repo_copy = PROJECT_ROOT / name
            self.assertTrue(bundled.is_file(), bundled)
            self.assertEqual(bundled.read_text(encoding="utf-8"), repo_copy.read_text(encoding="utf-8"))
            self.assertEqual(cli._linux_asset(name), bundled)

    def test_resolve_and_install_local_bin_handles_uv_tool_and_replace(self) -> None:
        from lumitron_host import cli

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tool_bin_dir = root / "uv-tool" / "bin"
            tool_bin_dir.mkdir(parents=True)
            fake_py = tool_bin_dir / "python"
            fake_py.write_text("", encoding="utf-8")
            tool_lumitron = tool_bin_dir / "lumitron"
            tool_lumitron.write_text("#!/bin/sh\n", encoding="utf-8")

            with mock.patch.object(cli.sys, "executable", str(fake_py)):
                self.assertEqual(cli._resolve_lumitron_bin(), tool_lumitron)

            # Replacing an older checkout symlink
            old_target = root / "old-checkout" / "lumitron"
            old_target.parent.mkdir()
            old_target.write_text("", encoding="utf-8")
            local_bin = root / "home" / ".local" / "bin" / "lumitron"
            local_bin.parent.mkdir(parents=True)
            local_bin.symlink_to(old_target)

            msg1 = cli._install_local_bin(tool_lumitron, local_bin)
            self.assertIn("Linked", msg1)
            self.assertEqual(local_bin.resolve(), tool_lumitron.resolve())

            # Second run with the same target keeps it intact
            msg2 = cli._install_local_bin(tool_lumitron, local_bin)
            self.assertIn("Keeping", msg2)
            self.assertEqual(local_bin.resolve(), tool_lumitron.resolve())

    def test_fresh_install_shifts_http_port_on_conflict_and_keeps_existing_config(self) -> None:
        import socket
        from lumitron_host import cli
        from lumitron_host.config import AppConfig

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen(1)
            busy_port = occupied.getsockname()[1]

            picked = cli._pick_free_http_port(busy_port)
            self.assertGreater(picked, busy_port)

            with tempfile.TemporaryDirectory() as tmp:
                cfg_path = Path(tmp) / "config.toml"
                cfg = AppConfig()
                cfg.config_path = cfg_path
                cfg.corner.http_port = busy_port

                with mock.patch("builtins.print"):
                    cli._ensure_install_config(cfg)
                self.assertEqual(cfg.corner.http_port, picked)
                self.assertEqual(AppConfig.load(cfg_path).corner.http_port, picked)

                # Existing config is kept even if its port is currently in use (e.g. own running daemon)
                cfg2 = AppConfig()
                cfg2.config_path = cfg_path
                cfg2.corner.http_port = busy_port
                cfg2.save()
                with mock.patch("builtins.print"):
                    cli._ensure_install_config(cfg2)
                self.assertEqual(cfg2.corner.http_port, busy_port)

    def test_linux_install_restarts_already_running_service(self) -> None:
        from lumitron_host import cli
        from lumitron_host.config import AppConfig

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AppConfig()
            cfg.config_path = root / "config.toml"
            cfg.save()
            fake_bin = root / "bin" / "lumitron"
            fake_bin.parent.mkdir()
            fake_bin.write_text("", encoding="utf-8")
            local_bin = root / "local_bin" / "lumitron"
            apps_dir = root / "apps"
            icons_dir = root / "icons"

            autostart = mock.Mock()
            autostart.install_unit.return_value = root / "lumitron.service"
            autostart.enable.return_value = "Enabled and started lumitron.service."
            layer = SimpleNamespace(name="linux", autostart=lambda src: autostart)

            seen_cmds: list[list[str]] = []

            def fake_run(cmd, *a, **kw):
                seen_cmds.append(list(cmd))
                # Legacy service inactive (1), lumitron.service already active (0)
                if cmd[:3] == ["systemctl", "--user", "is-active"] and cmd[-1] == cli.SERVICE_NAME:
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd[:3] == ["systemctl", "--user", "restart"]:
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                return SimpleNamespace(returncode=1, stdout="", stderr="")

            with mock.patch.object(cli.oslayer, "current", return_value=layer), \
                    mock.patch.object(cli, "migrate_install", return_value=[]), \
                    mock.patch.object(cli, "_resolve_lumitron_bin", return_value=fake_bin), \
                    mock.patch.object(cli, "LOCAL_BIN", local_bin), \
                    mock.patch.object(cli, "APPLICATIONS_DIR", apps_dir), \
                    mock.patch.object(cli, "ICONS_DIR", icons_dir), \
                    mock.patch.object(cli.subprocess, "run", side_effect=fake_run), \
                    mock.patch("lumitron_host.share_cmd.register_handler", return_value="ok"), \
                    mock.patch("builtins.print"):
                rc = cli._run_install(cfg, start_now=True)

            self.assertEqual(rc, 0)
            self.assertIn(["systemctl", "--user", "restart", cli.SERVICE_NAME], seen_cmds)
            self.assertTrue((apps_dir / "lumitron.desktop").is_file())
            self.assertEqual(local_bin.resolve(), fake_bin.resolve())



class InProcessHud(unittest.IsolatedAsyncioTestCase):
    """The tray app's in-process HUD (ui/inproc_hud.py) replaces the process launch when it is set."""

    def daemon(self, host):
        d = LGC6Daemon.__new__(LGC6Daemon)
        d.cfg = SimpleNamespace(corner=SimpleNamespace(show_popup=True, position="top-left", http_port=49999))
        d._popup_hide_task = None
        d._popup_proc = None
        d._popup_stderr_task = None
        d.popup_host = host
        d._popup_inproc = False
        return d

    async def test_show_and_hide_go_to_the_host(self):
        host = mock.Mock()
        host.show.return_value = True
        d = self.daemon(host)
        with mock.patch("lumitron_host.daemon.asyncio.create_subprocess_exec") as spawn:
            await d._show_corner_popup()
            await d._show_corner_popup()          # already shown: once
            await d._hide_corner_popup()
            await d._hide_corner_popup()
        spawn.assert_not_called()
        host.show.assert_called_once_with("top-left", 49999)
        host.hide.assert_called_once_with()

    async def test_a_failing_host_falls_back_to_a_process(self):
        host = mock.Mock()
        host.show.side_effect = RuntimeError("gone")
        d = self.daemon(host)
        launched = []

        async def fake_exec(*argv, **kw):
            launched.append(argv)
            raise OSError("not really")

        with mock.patch("lumitron_host.daemon.asyncio.create_subprocess_exec", fake_exec), \
                mock.patch("lumitron_host.daemon.ui.window_path", return_value=Path(__file__)):
            await d._show_corner_popup()
        self.assertEqual(len(launched), 1)
        self.assertIn("--port", launched[0])
        self.assertEqual(launched[0][launched[0].index("--port") + 1], "49999")
        self.assertFalse(d._popup_inproc)


def _pyside():
    try:
        import PySide6.QtQml  # noqa: F401
    except ImportError:
        return False
    return True


@unittest.skipUnless(_pyside(), "needs PySide6 (the ui extra)")
class InProcessHudQml(unittest.TestCase):
    def test_creates_fresh_windows_with_the_corner(self):
        # Own process: a QApplication left alive here would break the tray app tests' own one.
        import os
        import subprocess

        script = """
from PySide6.QtWidgets import QApplication
from lumitron_host.ui.inproc_hud import create_hud_host
app = QApplication(["test"])
hud = create_hud_host(app)
assert hud is not None
seen = []
for _ in range(2):
    hud.show("bottom-right", 49998)
    app.processEvents()
    w = hud._win
    seen.append(w)
    assert w.isVisible()
    assert w.property("corner") == "bottom-right", w.property("corner")
    assert w.property("daemonPort") == 49998
    assert w.property("cornerRight") is True
    hud.hide()
    app.processEvents()
    assert hud._win is None
assert seen[0] is not seen[1]
print("OK")
"""
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
        r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertIn("OK", r.stdout)

if __name__ == "__main__":
    unittest.main()
