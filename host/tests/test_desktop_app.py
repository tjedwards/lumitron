"""The Windows desktop app (tray + in-process daemon), its frozen entry, and the daemon's Windows wiring.

DaemonThread and the entry's control flow are Qt-free and run on every OS; the tray itself runs only where PySide6
is installed (CI windows-latest installs the ui extra), headless via QT_QPA_PLATFORM=offscreen.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lumitron_host import desktop_app, ui

HAVE_PYSIDE = importlib.util.find_spec("PySide6") is not None
ENTRY = Path(__file__).resolve().parents[1] / "packaging" / "windows" / "lumitron_app.py"


class FakeDaemon:
    """Stands in for LGC6Daemon: run() waits for _stop_event like the real one."""

    def __init__(self, stop_after: float | None = None, fail: bool = False):
        self._stop_event = asyncio.Event()
        self.stop_after = stop_after
        self.fail = fail
        self.shut_down = False
        self.notifier = None

    async def run(self) -> None:
        if self.fail:
            raise RuntimeError("daemon crashed")
        if self.stop_after is not None:
            # e.g. HostUpdateSource.on_restart after "Update now" started the installer
            asyncio.get_running_loop().call_later(self.stop_after, self._stop_event.set)
        await self._stop_event.wait()
        self.shut_down = True

    async def _open_lumitron_ui(self, tab=None):
        return 200, {"ok": True, "thread": threading.current_thread().name}


class DaemonThreadTests(unittest.TestCase):
    def test_stop_request_finishes_the_daemon(self):
        dt = desktop_app.DaemonThread(FakeDaemon)
        self.assertTrue(dt.start())
        self.assertFalse(dt.should_quit())
        dt.request_stop()
        self.assertTrue(dt.finished.wait(5))
        self.assertTrue(dt.daemon.shut_down)
        self.assertTrue(dt.should_quit())
        self.assertIsNone(dt.error)
        dt.request_stop()  # idempotent, after the loop closed

    def test_daemon_stopping_itself_ends_the_app(self):
        """The update path: on_restart sets _stop_event inside the daemon; the app must notice and quit."""
        dt = desktop_app.DaemonThread(lambda: FakeDaemon(stop_after=0.05))
        dt.start()
        self.assertTrue(dt.finished.wait(5))
        self.assertTrue(dt.should_quit())
        self.assertIsNone(dt.submit(lambda: dt.daemon._open_lumitron_ui()))

    def test_crash_is_reported_and_ends_the_app(self):
        dt = desktop_app.DaemonThread(lambda: FakeDaemon(fail=True))
        with self.assertLogs("lumitron_host.desktop_app", "ERROR"):
            dt.start()
            self.assertTrue(dt.finished.wait(5))
        self.assertIsInstance(dt.error, RuntimeError)
        self.assertTrue(dt.should_quit())

    def test_factory_failure_does_not_hang_start(self):
        def broken():
            raise ValueError("bad config")

        dt = desktop_app.DaemonThread(broken)
        with self.assertLogs("lumitron_host.desktop_app", "ERROR"):
            self.assertFalse(dt.start(timeout=5))
        self.assertIsInstance(dt.error, ValueError)

    def test_submit_runs_on_the_daemon_loop(self):
        dt = desktop_app.DaemonThread(FakeDaemon, name="lumitron-daemon-test")
        dt.start()
        try:
            code, body = dt.submit(lambda: dt.daemon._open_lumitron_ui()).result(5)
            self.assertEqual((code, body["thread"]), (200, "lumitron-daemon-test"))
        finally:
            dt.request_stop()
            dt.join(5)

    def test_quit_before_the_loop_exists_still_stops(self):
        gate = threading.Event()

        def slow_factory():
            gate.wait(5)
            return FakeDaemon()

        dt = desktop_app.DaemonThread(slow_factory)
        dt._thread.start()
        dt.request_stop()  # loop / daemon not there yet
        gate.set()
        self.assertTrue(dt.finished.wait(5))

    def test_stop_grace_caps_a_hung_shutdown(self):
        dt = desktop_app.DaemonThread(FakeDaemon)
        dt.stop_requested_at = time.monotonic()
        self.assertFalse(dt.should_quit())
        self.assertTrue(dt.should_quit(now=dt.stop_requested_at + desktop_app.STOP_GRACE_S + 1))
        self.assertAlmostEqual(dt.remaining_grace(now=dt.stop_requested_at + 3.0), desktop_app.STOP_GRACE_S - 3.0)
        self.assertEqual(dt.remaining_grace(now=dt.stop_requested_at + desktop_app.STOP_GRACE_S + 1), 0.0)

    def test_submit_closes_coroutine_on_closed_loop_race(self):
        dt = desktop_app.DaemonThread(FakeDaemon)
        dt.loop = mock.Mock()
        dt.loop.is_closed.return_value = False
        created = []

        async def work():
            return 1

        def factory():
            c = work()
            created.append(c)
            return c

        with mock.patch("asyncio.run_coroutine_threadsafe", side_effect=RuntimeError("loop closed")):
            self.assertIsNone(dt.submit(factory))
        self.assertEqual(len(created), 1)
        self.assertIsNone(created[0].cr_frame)  # closed, not leaked

    def test_default_daemon_factory_calls_app_config_load_without_args(self):
        cfg = object()
        fake_daemon = object()
        with mock.patch("lumitron_host.config.AppConfig.load", return_value=cfg) as load, \
                mock.patch("lumitron_host.daemon.LGC6Daemon", return_value=fake_daemon) as daemon_cls:
            self.assertIs(desktop_app.default_daemon_factory(), fake_daemon)
        load.assert_called_once_with()
        daemon_cls.assert_called_once_with(cfg)


@unittest.skipUnless(HAVE_PYSIDE, "PySide6 not installed (uv sync --extra ui)")
class TrayAppRun(unittest.TestCase):
    def test_app_quits_when_the_daemon_stops(self):
        from lumitron_host import oslayer

        env = {"QT_QPA_PLATFORM": "offscreen"}
        layer = oslayer.current()
        with mock.patch.dict(os.environ, env), mock.patch.object(desktop_app, "setup_logging"), \
                mock.patch.object(layer, "prepare_app", create=True):
            t0 = time.monotonic()
            rc = desktop_app.run([], factory=lambda: FakeDaemon(stop_after=0.3))
        self.assertEqual(rc, 0)
        self.assertLess(time.monotonic() - t0, desktop_app.STOP_GRACE_S)


def load_entry():
    spec = importlib.util.spec_from_file_location("lumitron_app_under_test", ENTRY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FrozenEntry(unittest.TestCase):
    def setUp(self):
        self.app = load_entry()

    def test_selfcheck_reports_each_module_and_fails_on_a_missing_one(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "selfcheck.txt"
            with mock.patch.object(self.app, "SELFCHECK_MODULES", ("json", "serial.tools.list_ports")), \
                    mock.patch("serial.tools.list_ports.comports", return_value=[]):
                self.assertEqual(self.app.main(["Lumitron.exe", "--selfcheck", str(out)]), 0)
            text = out.read_text(encoding="utf-8")
            self.assertIn("ok   json", text)
            self.assertIn("ok   comports: 0", text)
            with mock.patch.object(self.app, "SELFCHECK_MODULES", ("json", "no_such_module_xyz")):
                self.assertEqual(self.app.main(["Lumitron.exe", "--selfcheck", str(out)]), 1)
            self.assertIn("FAIL no_such_module_xyz", out.read_text(encoding="utf-8"))

    def test_ui_host_and_cli_dispatch(self):
        with mock.patch("lumitron_host.ui.pyside_host.main", return_value=0) as host:
            self.assertEqual(self.app.main(["Lumitron.exe", "--ui-host", "manager", "--tab", "scenes"]), 0)
        host.assert_called_once_with(["Lumitron.exe", "manager", "--tab", "scenes"])
        with mock.patch("lumitron_host.cli.main", return_value=3) as cli:
            self.assertEqual(self.app.main(["Lumitron.exe", "status"]), 3)
        cli.assert_called_once_with(["status"])
        self.assertFalse(self.app._HARD_EXIT[0])

    def test_second_instance_raises_the_running_one(self):
        with mock.patch.object(self.app, "_hold_app_mutex", return_value=(None, False)), \
                mock.patch.object(self.app, "_raise_running_app") as raise_it, \
                mock.patch("lumitron_host.desktop_app.run") as run:
            self.assertEqual(self.app.main(["Lumitron.exe"]), 0)
        raise_it.assert_called_once()
        run.assert_not_called()

    def test_primary_runs_the_tray_app_and_keeps_the_mutex(self):
        with mock.patch.object(self.app, "_hold_app_mutex", return_value=(1234, True)), \
                mock.patch.object(self.app, "_release_mutex") as release, \
                mock.patch("lumitron_host.host_update.prune"), \
                mock.patch("lumitron_host.host_update.apply_pending_at_startup", return_value=None), \
                mock.patch("lumitron_host.desktop_app.run", return_value=0) as run:
            self.assertEqual(self.app.main(["Lumitron.exe"]), 0)
        run.assert_called_once_with([])
        release.assert_not_called()  # the kernel releases it when the process is gone
        self.assertTrue(self.app._HARD_EXIT[0])

    def test_debug_flag_routes_to_tray_app(self):
        with mock.patch.object(self.app, "_hold_app_mutex", return_value=(1234, True)), \
                mock.patch("lumitron_host.host_update.prune"), \
                mock.patch("lumitron_host.host_update.apply_pending_at_startup", return_value=None), \
                mock.patch("lumitron_host.desktop_app.run", return_value=0) as run, \
                mock.patch("lumitron_host.cli.main") as cli:
            self.assertEqual(self.app.main(["Lumitron.exe", "--debug"]), 0)
        run.assert_called_once_with(["--debug"])
        cli.assert_not_called()

    def test_raise_running_app_calls_app_config_load_without_args(self):
        cfg = SimpleNamespace(corner=SimpleNamespace(http_port=18765))
        resp = mock.Mock()
        with mock.patch("lumitron_host.oslayer.windows.adapters.allow_foreground") as allow, \
                mock.patch("lumitron_host.config.AppConfig.load", return_value=cfg) as load, \
                mock.patch("urllib.request.urlopen", return_value=resp) as urlopen:
            self.app._raise_running_app()
        allow.assert_called_once_with()
        load.assert_called_once_with()
        req = urlopen.call_args.args[0]
        self.assertEqual(req.full_url, "http://127.0.0.1:18765/lumitron/ui")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("X-lumitron"), "app")
        resp.close.assert_called_once_with()

    def test_pending_update_restarts_before_the_app(self):
        with mock.patch.object(self.app, "_hold_app_mutex", return_value=(1234, True)), \
                mock.patch("lumitron_host.host_update.prune"), \
                mock.patch("lumitron_host.host_update.apply_pending_at_startup",
                           return_value=SimpleNamespace(kind="restarting")), \
                mock.patch("lumitron_host.desktop_app.run") as run:
            self.assertEqual(self.app.main(["Lumitron.exe"]), 0)
        run.assert_not_called()

    def test_hard_exit_only_after_the_tray_app(self):
        with self.assertRaises(SystemExit):
            self.app._exit(0)
        self.app._HARD_EXIT[0] = True
        with mock.patch("os._exit") as hard:
            self.app._exit(0)
        hard.assert_called_once_with(0)


class TrayRestart(unittest.TestCase):
    def test_restart_spawns_a_waiting_copy_then_stops(self):
        calls = []
        dt = SimpleNamespace(request_stop=lambda: calls.append("stop"))
        acts = desktop_app.InProcessTrayActions(dt, SimpleNamespace())
        with mock.patch.object(desktop_app, "spawn_restart", lambda: calls.append("spawn")):
            acts.restart_app()
        self.assertEqual(calls, ["spawn", "stop"])

    def test_no_successor_means_no_quit(self):
        calls = []
        dt = SimpleNamespace(request_stop=lambda: calls.append("stop"))
        acts = desktop_app.InProcessTrayActions(dt, SimpleNamespace())

        def boom():
            raise OSError("cannot start")
        with mock.patch.object(desktop_app, "spawn_restart", boom):
            acts.restart_app()
        self.assertEqual(calls, [])

    def test_restart_argv_names_the_wait_flag(self):
        argv = desktop_app.restart_argv()
        self.assertEqual(argv[-1], desktop_app.RESTART_FLAG)
        self.assertTrue(Path(argv[-2]).name == "lumitron_app.py" or getattr(sys, "frozen", False))
        seen = []
        desktop_app.spawn_restart(popen=lambda a, **kw: seen.append((a, kw)))
        self.assertEqual(seen[0][0], argv)

    def test_entry_flag_matches(self):
        spec = importlib.util.spec_from_file_location(
            "lumitron_app_flag", Path(__file__).resolve().parents[1] / "packaging" / "windows" / "lumitron_app.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.RESTART_FLAG, desktop_app.RESTART_FLAG)


class SystemdRestart(unittest.TestCase):
    def test_refuses_outside_systemd(self):
        from lumitron_host.daemon import LGC6Daemon

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("INVOCATION_ID", None)
            self.assertIn("systemd", LGC6Daemon.restart_service(SimpleNamespace()))

    def test_queues_the_unit_restart(self):
        from lumitron_host import daemon

        for ui_open in (False, True):
            marks = []
            fake = SimpleNamespace(mark_reopen_manager=lambda: marks.append(1))
            with mock.patch.dict(os.environ, {"INVOCATION_ID": "x"}), \
                    mock.patch("shutil.which", return_value="/usr/bin/systemctl"), \
                    mock.patch("subprocess.run", return_value=SimpleNamespace(returncode=0 if ui_open else 3)) as run, \
                    mock.patch("subprocess.Popen") as popen:
                self.assertIsNone(daemon.LGC6Daemon.restart_service(fake))
            self.assertEqual(popen.call_args[0][0],
                             ["systemctl", "--user", "--no-block", "restart", "lumitron.service"])
            self.assertEqual(marks, [1] if ui_open else [])
            stops = [c for c in run.call_args_list if "stop" in c[0][0]]
            self.assertEqual(len(stops), 1 if ui_open else 0)

    def test_reopen_marker_fresh_then_stale(self):
        from lumitron_host import daemon

        with tempfile.TemporaryDirectory() as d:
            layer = SimpleNamespace(paths=SimpleNamespace(state_dir=Path(d)))
            opened = []

            async def open_ui():
                opened.append(1)
                return 200, {}
            fake = SimpleNamespace(os=layer, _open_lumitron_ui=open_ui)
            fake._reopen_marker = lambda: daemon.LGC6Daemon._reopen_marker(fake)
            run = lambda: asyncio.run(daemon.LGC6Daemon.reopen_manager_after_restart(fake, delay_s=0))

            self.assertFalse(run())                               # no marker: nothing
            daemon.LGC6Daemon.mark_reopen_manager(fake)
            self.assertTrue(run())                                # fresh: reopened, marker gone
            self.assertFalse((Path(d) / "reopen-manager").exists())
            (Path(d) / "reopen-manager").write_text(str(time.time() - 600))
            self.assertFalse(run())                               # stale: dropped
            self.assertEqual(opened, [1])

    def test_windows_restart_marks_an_open_manager(self):
        marks, calls = [], []
        daemon_obj = SimpleNamespace(_ui_proc=SimpleNamespace(returncode=None),
                                     mark_reopen_manager=lambda: marks.append(1))
        dt = SimpleNamespace(daemon=daemon_obj, request_stop=lambda: calls.append("stop"))
        with mock.patch.object(desktop_app, "spawn_restart", lambda: None):
            desktop_app.InProcessTrayActions(dt, SimpleNamespace()).restart_app()
        self.assertEqual((marks, calls), ([1], ["stop"]))


class FirstStartSetup(unittest.TestCase):
    """No pairing saved (a new install): the app opens the Manager at start, which opens USB setup."""

    def run_with(self, state: str | Exception, enabled: bool = True) -> tuple[bool, mock.Mock]:
        def pairing_state() -> str:
            if isinstance(state, Exception):
                raise state
            return state

        ctl = SimpleNamespace(pc=SimpleNamespace(enabled=enabled), pairing_state=pairing_state)
        actions = mock.Mock()
        opened = desktop_app.open_manager_if_unpaired(SimpleNamespace(daemon=SimpleNamespace(lumitron=ctl)), actions)
        return opened, actions

    def test_unpaired_opens_the_manager(self) -> None:
        opened, actions = self.run_with("none")
        self.assertTrue(opened)
        actions.open_manager.assert_called_once_with()

    def test_paired_refused_disabled_or_broken_stay_in_the_tray(self) -> None:
        for state, enabled in (("ok", True), ("refused", True), ("none", False), (RuntimeError("x"), True)):
            with self.subTest(state=state, enabled=enabled):
                opened, actions = self.run_with(state, enabled)
                self.assertFalse(opened)
                actions.open_manager.assert_not_called()

    def test_no_daemon_controller(self) -> None:
        actions = mock.Mock()
        self.assertFalse(desktop_app.open_manager_if_unpaired(SimpleNamespace(daemon=None), actions))
        actions.open_manager.assert_not_called()


class UiLaunch(unittest.TestCase):
    def test_frozen_app_dispatches_its_own_ui_host(self):
        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.dict(os.environ, {ui.HOST_ENV: "pyside"}):
            self.assertEqual(ui.qml_argv("manager", ["--tab", "x"]), [sys.executable, "--ui-host", "manager", "--tab", "x"])

    def test_spawn_kwargs(self):
        kw = ui.spawn_kwargs()
        if sys.platform == "win32":
            self.assertIn("creationflags", kw)
        else:
            self.assertEqual(kw, {})


class DaemonWindowsWiring(unittest.IsolatedAsyncioTestCase):
    def make(self):
        from lumitron_host.daemon import LGC6Daemon

        d = LGC6Daemon.__new__(LGC6Daemon)
        d.screen_locked = d.corner_parked = d.suspending = False
        d.panel_off_by_daemon = False
        d.panel_off_reason = None
        d.idle_active = False
        d.display_off = False
        d.calls = []

        async def off(reason):
            d.calls.append(("off", reason))
            d.panel_off_by_daemon, d.panel_off_reason = True, reason

        async def on(reason):
            d.calls.append(("on", reason))
            d.panel_off_by_daemon, d.panel_off_reason = False, None

        d._turn_panel_off, d._turn_panel_on = off, on
        return d

    async def test_display_off_blanks_and_on_restores_only_its_own_blank(self):
        d = self.make()
        await d._on_display_state("off")
        await d._on_display_state("dimmed")
        await d._on_display_state("on")
        self.assertEqual(d.calls, [("off", "display"), ("on", "activity")])
        self.assertFalse(d.idle_active)  # the idle monitor's state is untouched
        d.panel_off_by_daemon, d.panel_off_reason = True, "idle"
        await d._on_display_state("on")
        self.assertEqual(len(d.calls), 2)  # an idle blank stays for the idle monitor to undo
        d.screen_locked, d.panel_off_by_daemon = True, False
        await d._on_display_state("off")
        self.assertEqual(len(d.calls), 2)  # the lock path owns the panel then

    async def test_manager_is_one_child_process_raised_or_spawned(self):
        d = self.make()
        d.cfg = SimpleNamespace(corner=SimpleNamespace(http_port=49153))
        d.os = SimpleNamespace(name="windows", activate_window=mock.AsyncMock(return_value=True))
        proc = SimpleNamespace(pid=42, returncode=None, terminate=mock.Mock(), kill=mock.Mock(),
                               wait=mock.AsyncMock(return_value=0))
        with mock.patch("asyncio.create_subprocess_exec", mock.AsyncMock(return_value=proc)) as spawn:
            code, body = await d._open_lumitron_ui(tab="settings", scene="screen")
            self.assertEqual((code, body["action"]), (200, "spawned"))
            code, body = await d._open_lumitron_ui()
            self.assertEqual((code, body["action"]), (200, "activated"))
        spawn.assert_awaited_once()
        argv = spawn.await_args.args
        self.assertIn("--api", argv)
        self.assertEqual(argv[argv.index("--api") + 1], "http://127.0.0.1:49153")
        self.assertEqual(argv[argv.index("--tab") + 1], "settings")
        self.assertEqual(argv[argv.index("--scene") + 1], "screen")
        d.os.activate_window.assert_awaited_once_with("Lumitron", pid=42)
        await d._close_lumitron_ui_process()
        proc.terminate.assert_called_once()
        self.assertIsNone(d._ui_proc)

    async def test_manager_linux_systemd_passes_configured_api_port(self):
        d = self.make()
        d.cfg = SimpleNamespace(corner=SimpleNamespace(http_port=49153))
        d.os = SimpleNamespace(name="linux", activate_window=mock.AsyncMock(return_value=True))
        calls: list[tuple[str, ...]] = []

        async def fake_exec(*argv, **kw):
            calls.append(argv)
            # First call is `systemctl --user is-active` (inactive -> rc=3), second is `systemd-run` (rc=0)
            rc = 3 if argv[0] == "systemctl" else 0
            return SimpleNamespace(returncode=rc, communicate=mock.AsyncMock(return_value=(b"", b"")))

        with mock.patch("lumitron_host.daemon.asyncio.create_subprocess_exec", fake_exec), \
                mock.patch.dict(os.environ, {"LUMITRON_UI_HOST": "qml6"}):
            code, body = await d._open_lumitron_ui(tab="scenes", scene="fire")
        self.assertEqual((code, body["action"]), (200, "spawned"))
        self.assertEqual(len(calls), 2)
        spawn_argv = calls[1]
        self.assertEqual(spawn_argv[0], "systemd-run")
        self.assertEqual(
            spawn_argv[spawn_argv.index("--") + 1:],
            ("--api", "http://127.0.0.1:49153", "--tab", "scenes", "--scene", "fire"),
        )

    async def test_manager_not_spawned_after_stop_and_kill_waits(self):
        d = self.make()
        d.os = SimpleNamespace(name="windows", activate_window=mock.AsyncMock(return_value=True))
        d._stop_event = asyncio.Event()
        d._stop_event.set()
        with mock.patch("asyncio.create_subprocess_exec", mock.AsyncMock()) as spawn:
            code, _body = await d._open_lumitron_ui()
        self.assertEqual(code, 503)
        spawn.assert_not_awaited()

        wait_calls = 0

        async def slow_then_done():
            nonlocal wait_calls
            wait_calls += 1
            if wait_calls == 1:
                await asyncio.sleep(10)
            return -9

        proc = SimpleNamespace(pid=99, returncode=None, terminate=mock.Mock(), kill=mock.Mock(),
                               wait=slow_then_done)
        d._ui_proc = proc
        await d._close_lumitron_ui_process(timeout_s=0.01)
        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()
        self.assertIsNone(d._ui_proc)
        self.assertEqual(wait_calls, 2)


class ScreenMirrorGuard(unittest.IsolatedAsyncioTestCase):
    async def test_not_supported_off_linux_and_windows(self):
        from lumitron_host.config import ScreenConfig
        from lumitron_host.screen import ScreenMirror

        m = ScreenMirror(ScreenConfig(), on_select_start=None, notify=None)
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(m, "_ensure_worker") as worker:
            state = await m.select()
        worker.assert_not_called()
        self.assertIn("not supported", m.error)
        self.assertEqual(state["state"] if "state" in state else m.state, "off")

    async def test_spawn_overlay_passes_http_port(self):
        from lumitron_host.config import ScreenConfig
        from lumitron_host.screen import ScreenMirror

        m = ScreenMirror(ScreenConfig(), http_port=49153)
        proc = SimpleNamespace(returncode=None, stderr=None, wait=mock.AsyncMock(return_value=0))
        with mock.patch.object(m, "_ensure_capture_exclusion", mock.AsyncMock()), \
                mock.patch.object(m, "_suspend_dim", mock.AsyncMock()), \
                mock.patch("lumitron_host.screen.asyncio.create_subprocess_exec",
                           mock.AsyncMock(return_value=proc)) as spawn, \
                mock.patch.dict(os.environ, {"LUMITRON_UI_HOST": "qml6"}):
            await m._spawn_overlay()
            if m._overlay_watch is not None:
                await m._overlay_watch
        spawn.assert_awaited_once()
        argv = spawn.await_args.args
        self.assertEqual(argv[0], "qml6")
        self.assertTrue(argv[1].endswith("screen_overlay.qml"))
        self.assertEqual(argv[2:], ("--", "--port", "49153"))


class CliInstallWindows(unittest.TestCase):
    def test_install_writes_config_and_enables_autostart(self):
        from lumitron_host import cli

        cfg = mock.Mock()
        cfg.config_path.exists.return_value = False
        autostart = mock.Mock()
        autostart.enable.return_value = "Lumitron starts at login"
        layer = SimpleNamespace(name="windows", autostart=lambda *a: autostart)
        with mock.patch.object(cli.oslayer, "current", return_value=layer), mock.patch("builtins.print"):
            self.assertEqual(cli._run_install(cfg, start_now=False), 0)
        cfg.save.assert_called_once()
        autostart.enable.assert_called_once_with(start_now=False)

    def test_cli_ui_allows_foreground_before_daemon_call(self):
        from lumitron_host import cli

        order = []
        layer = SimpleNamespace(allow_foreground=lambda: order.append("allow"))
        with mock.patch.object(cli.oslayer, "current", return_value=layer), \
                mock.patch.object(cli, "_daemon_lumitron_call",
                                  side_effect=lambda *a: order.append("call") or (200, {"action": "activated"})), \
                mock.patch("builtins.print"):
            rc = cli._run_lumitron_via_daemon(mock.Mock(), SimpleNamespace(), "ui")
        self.assertEqual(rc, 0)
        self.assertEqual(order, ["allow", "call"])

    def test_cli_ui_direct_passes_configured_api_port(self):
        from lumitron_host import cli

        cfg = SimpleNamespace(corner=SimpleNamespace(http_port=49153))
        seen: list[list[str]] = []

        def fake_run(argv, *a, **kw):
            seen.append(list(argv))
            return SimpleNamespace(returncode=3 if argv[0] == "systemctl" else 0)

        with mock.patch.object(cli.oslayer, "current", return_value=SimpleNamespace(name="linux")), \
                mock.patch.object(cli.subprocess, "run", side_effect=fake_run), \
                mock.patch.dict(os.environ, {"LUMITRON_UI_HOST": "qml6"}):
            self.assertEqual(cli._lumitron_ui_direct(cfg), 0)
        self.assertEqual(seen[1][seen[1].index("--") + 1:], ["--api", "http://127.0.0.1:49153"])

        with mock.patch.object(cli.oslayer, "current", return_value=SimpleNamespace(name="windows")), \
                mock.patch.object(cli.subprocess, "Popen") as popen, \
                mock.patch.dict(os.environ, {"LUMITRON_UI_HOST": "pyside"}):
            self.assertEqual(cli._lumitron_ui_direct(cfg), 0)
        popen_argv = popen.call_args.args[0]
        self.assertEqual(popen_argv[-2:], ["--api", "http://127.0.0.1:49153"])


if __name__ == "__main__":
    unittest.main()
