"""OS layer: platform selection, the Windows stubs, the Linux adapters (mocked) and the daemon wiring."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lumitron_host import oslayer
from lumitron_host.oslayer import base
from lumitron_host.oslayer.null import NullLayer

LINUX = sys.platform.startswith("linux")
linux_only = unittest.skipUnless(LINUX, "Linux adapter (dbus_fast / evdev)")
HOST_SRC = Path(__file__).resolve().parents[1] / "src"


class Selection(unittest.TestCase):
    def tearDown(self):
        oslayer.set_current(None)

    def test_select_by_platform(self):
        self.assertEqual(oslayer.select("linux").name, "linux")
        self.assertEqual(oslayer.select("win32").name, "windows")
        self.assertEqual(oslayer.select("darwin").name, "unsupported")
        self.assertIsInstance(oslayer.select("darwin"), NullLayer)

    def test_current_is_memoised_and_replaceable(self):
        oslayer.set_current(None)
        first = oslayer.current()
        self.assertIs(first, oslayer.current())
        self.assertEqual(first.name, "linux" if LINUX else ("windows" if sys.platform == "win32" else "unsupported"))
        fake = NullLayer()
        oslayer.set_current(fake)
        self.assertIs(oslayer.current(), fake)

    def test_linux_paths_are_unchanged(self):
        paths = oslayer.select("linux").paths
        self.assertEqual(paths.config_dir, Path.home() / ".config" / "lumitron")
        self.assertEqual(paths.cache_dir, Path.home() / ".cache" / "lumitron")
        self.assertEqual(paths.state_dir, paths.cache_dir)

    @unittest.skipUnless(LINUX, "config paths of this machine")
    def test_config_and_state_paths_on_linux(self):
        from lumitron_host import config, lumitron_state

        self.assertEqual(config.CONFIG_DIR, Path.home() / ".config" / "lumitron")
        self.assertEqual(lumitron_state.STATE_PATH, Path.home() / ".cache" / "lumitron" / "lumitron_state.json")

    def test_capabilities(self):
        linux = oslayer.select("linux").caps
        self.assertTrue(linux.power_events and linux.screen_lock and linux.audio and linux.bluetooth)
        self.assertFalse(linux.display_state)
        self.assertFalse(any(oslayer.select("win32").caps))  # stubs until wave D
        self.assertEqual(set(linux._asdict()), set(base.Capabilities._fields))


class WindowsStubs(unittest.IsolatedAsyncioTestCase):
    """Run anywhere: the Windows layer is stdlib-only."""

    def setUp(self):
        self.win = oslayer.select("win32")
        cfg = SimpleNamespace(enabled=False)
        self.objs = {
            "power": self.win.power_events(),
            "lock": self.win.lock_monitor(),
            "display": self.win.display_state(),
            "keep": self.win.keep_awake(cfg),
            "pointer": self.win.pointer_tracker(cfg),
            "notify": self.win.notifier(),
            "autostart": self.win.autostart(),
            "lan": self.win.lan,
            "idle": self.win.idle_monitor(1000, None, None),
        }

    async def test_queries_report_unsupported(self):
        o = self.objs
        await o["power"].start(None, None)
        self.assertIsNone(await o["power"].acquire_delay("sleep", "x"))
        self.assertIsNone(await o["power"].acquire_delay("shutdown", "x"))
        self.assertFalse(await o["power"].is_shutting_down())
        await o["lock"].start(None)
        await o["display"].start(None)
        await o["keep"].inhibit()
        await o["keep"].uninhibit()
        self.assertFalse(o["pointer"].get_state()["available"])
        self.assertFalse(await self.win.wait_for_pointer_activity())
        self.assertFalse(await o["notify"].notify("t", "b"))
        self.assertFalse(o["autostart"].is_enabled())
        self.assertEqual(o["lan"].neighbour_ips(), [])
        self.assertFalse(await self.win.activate_window("Lumitron"))
        self.assertEqual(await self.win.audio().list_sinks(), ([], ""))
        self.assertFalse((await self.win.bluetooth().get_state())["available"])
        dim = self.win.display_dimmer(40)
        self.assertEqual((dim.dim_percent, dim.is_dimmed, dim.blacked_out, dim.normal_pct), (40, False, False, None))
        await dim.dim()
        await dim.restore()
        self.assertEqual(await dim.get_enabled_outputs(), [])

    async def test_mutations_raise_not_implemented(self):
        with self.assertRaises(NotImplementedError):
            await self.win.audio().set_default_sink("x")
        with self.assertRaises(NotImplementedError):
            await self.win.audio().set_all_sinks_mute(True)
        with self.assertRaises(NotImplementedError):
            await self.win.bluetooth().set_enabled(True)
        with self.assertRaises(NotImplementedError):
            await self.objs["pointer"].set_enabled(True)
        with self.assertRaises(NotImplementedError):
            self.objs["autostart"].enable()

    async def test_idle_stub_runs_until_stopped(self):
        idle = self.objs["idle"]
        task = asyncio.create_task(idle.run())
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        idle.stop()
        await asyncio.wait_for(task, 1.0)

    def test_stubs_name_their_win32_api(self):
        expected = {
            "power": "RegisterSuspendResumeNotification",
            "lock": "WTSRegisterSessionNotification",
            "display": "RegisterPowerSettingNotification",
            "keep": "SetThreadExecutionState",
            "pointer": "RegisterRawInputDevices",
            "autostart": "CurrentVersion\\Run",
            "lan": "GetIpNetTable2",
            "idle": "GetLastInputInfo",
        }
        for key, api in expected.items():
            self.assertIn(api, type(self.objs[key]).__doc__ or "", key)

    def test_stop_handler_uses_signal_not_add_signal_handler(self):
        loop = mock.Mock()
        with mock.patch.object(signal, "signal") as sig:
            self.win.install_stop_handler(loop, lambda: None)
        loop.add_signal_handler.assert_not_called()
        self.assertIn(signal.SIGINT, [c.args[0] for c in sig.call_args_list])
        handler = sig.call_args_list[0].args[1]
        handler(signal.SIGINT, None)
        loop.call_soon_threadsafe.assert_called_once()


class WindowsPathsFallback(unittest.TestCase):
    def test_stdlib_fallback(self):
        from lumitron_host.oslayer.windows import paths as wp

        env = {"APPDATA": r"C:\Users\u\AppData\Roaming", "LOCALAPPDATA": r"C:\Users\u\AppData\Local"}
        with mock.patch.object(wp, "_platformdirs", return_value=None):
            p = wp.WindowsPaths(env)
            self.assertEqual(p.config_dir, Path(env["APPDATA"]) / "Lumitron")
            self.assertEqual(p.state_dir, Path(env["LOCALAPPDATA"]) / "Lumitron")
            self.assertEqual(p.cache_dir, Path(env["LOCALAPPDATA"]) / "Lumitron" / "Cache")
            self.assertEqual(p.log_dir, Path(env["LOCALAPPDATA"]) / "Lumitron" / "Logs")

    def test_platformdirs_when_installed(self):
        from lumitron_host.oslayer.windows import paths as wp

        fake = SimpleNamespace(
            user_config_dir=mock.Mock(return_value="/cfg"),
            user_cache_dir=mock.Mock(return_value="/cache"),
            user_state_dir=mock.Mock(return_value="/state"),
            user_log_dir=mock.Mock(return_value="/log"),
        )
        with mock.patch.object(wp, "_platformdirs", return_value=fake):
            p = wp.WindowsPaths({})
            self.assertEqual((p.config_dir, p.cache_dir, p.state_dir, p.log_dir),
                             (Path("/cfg"), Path("/cache"), Path("/state"), Path("/log")))
        fake.user_config_dir.assert_called_once_with("Lumitron", appauthor=False, roaming=True)
        fake.user_state_dir.assert_called_once_with("Lumitron", appauthor=False, roaming=False)


class SimulatedWindowsImport(unittest.TestCase):
    """`import lumitron_host` and the daemon/CLI import with sys.platform = win32 and no dbus_fast / gi."""

    def test_imports_without_linux_modules(self):
        code = textwrap.dedent(
            """
            import asyncio, importlib.abc, subprocess, signal, socket, sys
            class Block(importlib.abc.MetaPathFinder):
                def find_spec(self, name, path=None, target=None):
                    if name.split(".")[0] in ("dbus_fast", "gi"):
                        raise ImportError("blocked: " + name)
                    return None
            sys.meta_path.insert(0, Block())
            sys.platform = "win32"
            import lumitron_host, lumitron_host.cli, lumitron_host.daemon, lumitron_host.config
            from lumitron_host import oslayer
            assert oslayer.current().name == "windows", oslayer.current().name
            assert "dbus_fast" not in sys.modules
            print("OK", lumitron_host.config.CONFIG_DIR.name)
            """
        )
        env = {**os.environ, "PYTHONPATH": str(HOST_SRC), "APPDATA": "/tmp/appdata"}
        res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("OK Lumitron", res.stdout)


# --------------------------------------------------------------------------- Linux adapters


class FakeBus:
    def __init__(self, replies=None):
        self.calls = []
        self.handlers = []
        self.replies = replies or {}

    async def call(self, msg):
        self.calls.append(msg)
        r = self.replies.get(msg.member)
        return r(msg) if callable(r) else r

    def add_message_handler(self, h):
        self.handlers.append(h)

    def remove_message_handler(self, h):
        self.handlers.remove(h)


def ret(body=(), fds=()):
    from dbus_fast import MessageType

    return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=list(body), unix_fds=list(fds))


@linux_only
class LogindAdapter(unittest.IsolatedAsyncioTestCase):
    def make(self, bus):
        from lumitron_host.oslayer.linux.power import LogindPowerEvents
        from lumitron_host.oslayer.linux.session import LinuxBuses

        buses = LinuxBuses()
        buses.system_bus = bus
        return LogindPowerEvents(buses)

    async def test_start_matches_owner_first_then_signals(self):
        bus = FakeBus({"GetNameOwner": ret([":1.7"])})
        p = self.make(bus)
        await p.start(mock.AsyncMock(), mock.AsyncMock())
        self.assertEqual(bus.handlers, [p._handle_system_msg])
        self.assertEqual([m.member for m in bus.calls], ["AddMatch", "GetNameOwner", "AddMatch", "AddMatch"])
        self.assertIn("NameOwnerChanged", bus.calls[0].body[0])
        self.assertIn("PrepareForSleep", bus.calls[2].body[0])
        self.assertIn("PrepareForShutdown", bus.calls[3].body[0])
        self.assertEqual(p._logind_owner, ":1.7")
        await p.stop()
        self.assertEqual(bus.handlers, [])

    async def test_delay_lock_is_an_fd_released_once(self):
        r, w = os.pipe()
        os.close(r)
        bus = FakeBus({"Inhibit": ret(fds=[w])})
        p = self.make(bus)
        lock = await p.acquire_delay("sleep", "why")
        self.assertEqual(bus.calls[0].body, ["sleep", "LG C6 Integration", "why", "delay"])
        lock.release()
        lock.release()  # idempotent
        with self.assertRaises(OSError):
            os.fstat(w)

    async def test_no_bus_no_lock_not_shutting_down(self):
        p = self.make(None)
        self.assertIsNone(await p.acquire_delay("shutdown", "why"))
        self.assertFalse(await p.is_shutting_down())

    async def test_is_shutting_down_reads_the_property(self):
        bus = FakeBus({"Get": ret([SimpleNamespace(value=True)])})
        self.assertTrue(await self.make(bus).is_shutting_down())
        self.assertEqual(bus.calls[0].body, ["org.freedesktop.login1.Manager", "PreparingForShutdown"])


@linux_only
class SessionAdapters(unittest.IsolatedAsyncioTestCase):
    def buses(self, session=None):
        from lumitron_host.oslayer.linux.session import LinuxBuses

        b = LinuxBuses()
        b.session_bus = session
        return b

    async def test_lock_monitor_forwards_active_changed(self):
        from dbus_fast import Message, MessageType

        from lumitron_host.oslayer.linux.desktop import ScreenSaverLockMonitor

        bus = FakeBus()
        seen = []

        async def on_change(locked):
            seen.append(locked)

        mon = ScreenSaverLockMonitor(self.buses(bus))
        await mon.start(on_change)
        self.assertIn("ActiveChanged", bus.calls[0].body[0])
        sig = Message(message_type=MessageType.SIGNAL, interface="org.freedesktop.ScreenSaver",
                      member="ActiveChanged", path="/ScreenSaver", signature="b", body=[True])
        other = Message(message_type=MessageType.SIGNAL, interface="org.example", member="ActiveChanged",
                        path="/x", signature="b", body=[False])
        bus.handlers[0](other)
        bus.handlers[0](sig)
        await asyncio.sleep(0)
        self.assertEqual(seen, [True])
        await mon.stop()
        self.assertEqual(bus.handlers, [])

    async def test_notifier_keeps_the_desktop_channel(self):
        from lumitron_host.oslayer.linux.desktop import FreedesktopNotifier

        self.assertTrue(await FreedesktopNotifier(self.buses(None)).notify("t", "b"))  # no bus: skipped, as before
        bus = FakeBus()
        self.assertTrue(await FreedesktopNotifier(self.buses(bus)).notify("t", "b"))
        self.assertEqual(bus.calls[0].member, "Notify")
        self.assertEqual(bus.calls[0].body[3:5], ["t", "b"])

    async def test_layer_start_shares_the_system_bus_with_bluetooth(self):
        layer = oslayer.select("linux")
        sys_bus, ses_bus = mock.Mock(), mock.Mock()
        with mock.patch.object(type(layer.buses), "system", mock.AsyncMock(return_value=sys_bus)), \
                mock.patch.object(type(layer.buses), "session", mock.AsyncMock(return_value=ses_bus)):
            bt = layer.bluetooth()
            self.assertIsNone(bt.system_bus)
            await layer.start()
        self.assertIs(bt.system_bus, sys_bus)
        await layer.close()
        self.assertIsNone(bt.system_bus)


@linux_only
class LinuxFactories(unittest.TestCase):
    def test_factories_return_the_moved_adapters(self):
        from lumitron_host.config import CornerConfig, MouseConfig
        from lumitron_host.oslayer.linux import audio, bluetooth, kde, mouse, wayland_idle

        layer = oslayer.select("linux")
        pairs = [
            (layer.display_dimmer(30), kde.DisplayManager, base.DesktopDimmer),
            (layer.keep_awake(CornerConfig()), kde.PowerInhibitor, base.KeepAwake),
            (layer.pointer_tracker(MouseConfig()), mouse.MouseTracker, base.PointerTracker),
            (layer.audio(), audio.AudioManager, base.AudioBackend),
            (layer.bluetooth(), bluetooth.BluetoothManager, base.BluetoothBackend),
            (layer.idle_monitor(5000, None, None), wayland_idle.WaylandIdleMonitor, base.IdleMonitor),
        ]
        for obj, cls, iface in pairs:
            self.assertIsInstance(obj, cls)
            self.assertIsInstance(obj, iface)
        # registered (not subclassed) adapters still carry the interface flags
        self.assertTrue(pairs[3][0].available)
        self.assertTrue(pairs[1][0].supported and pairs[5][0].supported)

    def test_stop_handler_uses_add_signal_handler(self):
        loop = mock.Mock()
        stop = lambda: None  # noqa: E731
        oslayer.select("linux").install_stop_handler(loop, stop)
        loop.add_signal_handler.assert_has_calls([mock.call(signal.SIGTERM, stop), mock.call(signal.SIGINT, stop)])

    def test_arp_neighbours(self):
        from lumitron_host.oslayer.linux import discovery

        table = (
            "IP address       HW type     Flags       HW address            Mask     Device\n"
            "192.168.1.20     0x1         0x2         aa:bb:cc:dd:ee:ff     *        wlan0\n"
            "192.168.1.21     0x1         0x0         00:00:00:00:00:00     *        wlan0\n"
            "192.168.1.255    0x1         0x2         ff:ff:ff:ff:ff:ff     *        wlan0\n"
        )
        with mock.patch.object(discovery.Path, "read_text", return_value=table):
            self.assertEqual(oslayer.select("linux").lan.neighbour_ips(), ["192.168.1.20"])
        with mock.patch.object(discovery.Path, "read_text", side_effect=OSError):
            self.assertEqual(discovery.read_arp_peers(), [])

    def test_systemd_autostart(self):
        from lumitron_host.oslayer.linux.autostart import SystemdUserAutostart

        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "lumitron.service"
            src.write_text("[Unit]\nDescription=x\n", encoding="utf-8")
            calls = []

            def run(argv, **kw):
                calls.append(argv)
                return SimpleNamespace(returncode=0)

            a = SystemdUserAutostart(src, unit_dir=Path(d) / "user", run=run)
            dst = a.install_unit()
            self.assertEqual(dst.read_text(encoding="utf-8"), src.read_text(encoding="utf-8"))
            self.assertEqual(a.enable(start_now=False), "Enabled lumitron.service (not started yet).")
            self.assertEqual(a.enable(), "Enabled and started lumitron.service.")
            self.assertEqual(calls, [
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "lumitron.service"],
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "--now", "lumitron.service"],
            ])
            self.assertTrue(a.is_enabled())


# --------------------------------------------------------------------------- daemon wiring


class FakePower(base.PowerEvents):
    def __init__(self, log):
        self.log = log

    async def start(self, on_sleep, on_shutdown):
        self.log.append("power.start")
        self.handlers = (on_sleep, on_shutdown)

    async def stop(self):
        self.log.append("power.stop")

    async def acquire_delay(self, kind, why):
        self.log.append(f"delay.{kind}")
        log = self.log

        class Lock(base.DelayLock):
            def release(self):
                log.append(f"release.{kind}")

        return Lock()

    async def is_shutting_down(self):
        return False


class DaemonWiring(unittest.IsolatedAsyncioTestCase):
    async def test_setup_order_and_handlers(self):
        from lumitron_host.daemon import LGC6Daemon

        log = []
        layer = NullLayer()
        layer.start = mock.AsyncMock(side_effect=lambda: log.append("os.start"))
        layer.power_events = lambda: FakePower(log)
        lock = mock.Mock(start=mock.AsyncMock(side_effect=lambda cb: log.append("lock.start")),
                         stop=mock.AsyncMock())
        layer.lock_monitor = lambda: lock
        d = LGC6Daemon.__new__(LGC6Daemon)
        d.os, d.cfg, d.power = layer, SimpleNamespace(corner=SimpleNamespace()), None
        d._sleep_delay = d._shutdown_delay = None
        await d._setup_os()
        self.assertEqual(log, ["os.start", "lock.start", "power.start", "delay.sleep", "delay.shutdown"])
        self.assertEqual(d.power.handlers, (d._on_prepare_for_sleep, d._on_prepare_for_shutdown))
        lock.start.assert_awaited_once_with(d._on_screensaver_active_changed)

        await d._acquire_sleep_delay_lock()  # already held: no second lock
        self.assertEqual(log.count("delay.sleep"), 1)
        d._release_sleep_delay_lock()
        d._release_shutdown_delay_lock()
        self.assertEqual(log[-2:], ["release.sleep", "release.shutdown"])

    async def test_alert_lists_desktop_only_when_the_os_has_it(self):
        from lumitron_host.daemon import LGC6Daemon

        for available, expected in ((True, ["desktop"]), (False, [])):
            d = LGC6Daemon.__new__(LGC6Daemon)
            d.notifier = mock.Mock(notify=mock.AsyncMock(return_value=available))
            d.get_presence_info = lambda: {"presence": "present", "present": True}
            res = await d._send_smart_alert("hello")
            self.assertEqual(res["channels"], expected)

    def test_error_status(self):
        from lumitron_host.daemon import _error_status

        self.assertEqual(_error_status(NotImplementedError()), "501 Not Implemented")
        self.assertEqual(_error_status(RuntimeError()), "500 Internal Server Error")
        self.assertEqual(_error_status(ValueError(), "400 Bad Request"), "400 Bad Request")

    async def test_pointer_wait_goes_through_the_layer(self):
        from lumitron_host import daemon

        layer = NullLayer()
        layer.wait_for_pointer_activity = mock.AsyncMock(return_value=True)
        oslayer.set_current(layer)
        try:
            self.assertTrue(await daemon.wait_for_pointer_activity(5))
        finally:
            oslayer.set_current(None)
        layer.wait_for_pointer_activity.assert_awaited_once_with(5)


if __name__ == "__main__":
    unittest.main()
