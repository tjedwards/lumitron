"""Windows adapters (oslayer/windows): their logic against a fake Win32 API on every OS, and real-API smoke tests
that only run on Windows (CI windows-latest)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import ctypes
import socket
import struct
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from lumitron_host import oslayer
from lumitron_host.config import MouseConfig
from lumitron_host.oslayer.windows import WindowsLayer, adapters, capture, msgwindow, rawmouse, win32

WINDOWS = sys.platform == "win32"
windows_only = unittest.skipUnless(WINDOWS, "real Win32 API")


def fake_api(**overrides):
    """A stand-in for win32.api(): every function is a Mock returning success unless overridden."""
    user32 = mock.Mock(name="user32")
    for fn in ("PostMessageW", "RegisterSuspendResumeNotification", "RegisterPowerSettingNotification",
               "UnregisterSuspendResumeNotification", "UnregisterPowerSettingNotification",
               "ShutdownBlockReasonCreate", "ShutdownBlockReasonDestroy", "SetForegroundWindow",
               "GetLastInputInfo", "GetCursorPos", "IsWindowVisible"):
        getattr(user32, fn).return_value = 1
    user32.GetSystemMetrics.return_value = 0
    user32.IsIconic.return_value = 0
    user32.DefWindowProcW.return_value = 0
    user32.GetAsyncKeyState.return_value = 0
    kernel32 = mock.Mock(name="kernel32")
    kernel32.SetThreadExecutionState.return_value = win32.ES_CONTINUOUS
    kernel32.GetConsoleWindow.return_value = 0
    wtsapi32 = mock.Mock(name="wtsapi32")
    wtsapi32.WTSRegisterSessionNotification.return_value = 1
    ns = SimpleNamespace(user32=user32, kernel32=kernel32, wtsapi32=wtsapi32, iphlpapi=mock.Mock(), shcore=None,
                         shell32=None, get_last_error=lambda: 0, ULONG=ctypes.c_ulong, DWORD=ctypes.c_ulong,
                         HANDLER_ROUTINE=lambda fn: fn, WNDENUMPROC=lambda fn: fn)
    for k, v in overrides.items():
        setattr(ns, k, v)
    return ns


class FakeWindow(msgwindow.MessageWindow):
    """No thread: call() runs at once; tests dispatch messages themselves (from a worker thread when the handler
    blocks on the event loop, as the real window thread does)."""

    def __init__(self):
        super().__init__()
        self.hwnd = 0x1234
        self.calls = 0

    @property
    def running(self):
        return self.hwnd is not None

    def ensure_started(self, timeout=5.0):
        if self.hwnd is None:
            raise OSError("window gone")

    def call(self, fn):
        self.calls += 1
        fut = concurrent.futures.Future()
        self._run_call(fn, fut)
        return fut

    def stop(self, timeout=5.0):
        self.hwnd = None


class Win32Case(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.api = fake_api()
        win32.set_api(self.api)
        self.addCleanup(win32.set_api, None)
        self.win = FakeWindow()

    async def dispatch(self, msg, wparam=0, lparam=0):
        return await asyncio.to_thread(self.win.dispatch, self.win.hwnd, msg, wparam, lparam)


class Selection(unittest.TestCase):
    def test_win32_selects_windows_layer_and_imports_anywhere(self):
        layer = oslayer.select("win32")
        self.assertIsInstance(layer, WindowsLayer)
        self.assertEqual(layer.name, "windows")

    @unittest.skipIf(WINDOWS, "the real API exists there")
    def test_api_refuses_off_windows(self):
        win32.set_api(None)
        with self.assertRaises(OSError):
            win32.api()

    def test_guid_round_trip(self):
        g = win32.GUID.from_string(win32.GUID_CONSOLE_DISPLAY_STATE)
        self.assertEqual(str(g), win32.GUID_CONSOLE_DISPLAY_STATE)

    def test_power_setting_dword(self):
        g = win32.GUID.from_string(win32.GUID_CONSOLE_DISPLAY_STATE)
        buf = ctypes.create_string_buffer(bytes(g) + struct.pack("<II", 4, 2))
        guid, value = win32.power_setting_dword(ctypes.addressof(buf))
        self.assertEqual((guid, value), (win32.GUID_CONSOLE_DISPLAY_STATE, 2))
        short = ctypes.create_string_buffer(bytes(g) + struct.pack("<I", 1) + b"\x01")
        self.assertEqual(win32.power_setting_dword(ctypes.addressof(short))[1], None)


class MessageWindowLogic(Win32Case):
    async def test_handlers_first_result_wins_and_exceptions_are_contained(self):
        mw = msgwindow.MessageWindow()
        seen = []
        mw.add_handler(0x400, lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
        mw.add_handler(0x400, lambda *a: seen.append(a) or None)
        mw.add_handler(0x400, lambda *a: 7)
        mw.add_handler(0x400, lambda *a: 9)
        with self.assertLogs("lumitron_host.oslayer.windows", "ERROR"):
            self.assertEqual(mw.dispatch(1, 0x400, 2, 3), 7)
        self.assertEqual(seen, [(1, 0x400, 2, 3)])
        self.assertIsNone(mw.dispatch(1, 0x401, 0, 0))

    async def test_wndproc_defaults_close_and_destroy(self):
        mw = msgwindow.MessageWindow()
        self.api.user32.DefWindowProcW.return_value = 42
        self.assertEqual(mw._wndproc(5, 0x401, 0, 0), 42)
        self.assertEqual(mw._wndproc(5, win32.WM_CLOSE, 0, 0), 0)
        self.api.user32.DestroyWindow.assert_called_once_with(5)
        self.assertEqual(mw._wndproc(5, win32.WM_DESTROY, 0, 0), 0)
        self.api.user32.PostQuitMessage.assert_called_once_with(0)

    async def test_call_is_queued_and_run_by_wm_app(self):
        mw = msgwindow.MessageWindow()
        mw.hwnd = 5
        mw._thread = SimpleNamespace(is_alive=lambda: True)  # "running", and not this thread
        fut = mw.call(lambda: threading.current_thread().name)
        self.api.user32.PostMessageW.assert_called_once_with(5, win32.WM_APP, 0, 0)
        self.assertFalse(fut.done())
        mw._wndproc(5, win32.WM_APP, 0, 0)
        self.assertEqual(fut.result(0), threading.current_thread().name)
        boom = mw.call(lambda: 1 / 0)
        mw._wndproc(5, win32.WM_APP, 0, 0)
        with self.assertRaises(ZeroDivisionError):
            boom.result(0)

    async def test_call_fails_fast_when_post_fails(self):
        mw = msgwindow.MessageWindow()
        mw.hwnd = 5
        mw._thread = SimpleNamespace(is_alive=lambda: True)
        self.api.user32.PostMessageW.return_value = 0
        with self.assertRaises(OSError):
            mw.call(lambda: 1).result(0)
        self.assertEqual(len(mw._queue), 0)

    async def test_call_after_stop_or_hwnd_none_rejects_with_oserror(self):
        mw = msgwindow.MessageWindow()
        mw.hwnd = 5
        mw._thread = SimpleNamespace(is_alive=lambda: True, join=lambda t=None: None)
        mw.stop()
        self.api.user32.PostMessageW.reset_mock()
        with self.assertRaises(OSError):
            mw.call(lambda: 1).result(0)
        self.api.user32.PostMessageW.assert_not_called()

        # Race: ensure_started returns, but hwnd became None before PostMessageW
        mw2 = msgwindow.MessageWindow()
        mw2.hwnd = None
        mw2.ensure_started = lambda timeout=5.0: None
        with self.assertRaises(OSError):
            mw2.call(lambda: 1).result(0)
        self.api.user32.PostMessageW.assert_not_called()


class PowerEventsTests(Win32Case):
    async def asyncSetUp(self):
        self.events = []
        self.stop_requests = []

        async def on_sleep(v):
            self.events.append(("sleep", v))

        async def on_shutdown(v):
            self.events.append(("shutdown", v))

        self.power = adapters.Win32PowerEvents(self.win, lambda t: self.stop_requests.append(t))
        await self.power.start(on_sleep, on_shutdown)

    async def test_registers_suspend_resume_and_never_holds_lifetime_delays(self):
        self.api.user32.RegisterSuspendResumeNotification.assert_called_once_with(
            self.win.hwnd, win32.DEVICE_NOTIFY_WINDOW_HANDLE)
        self.assertIsNone(await self.power.acquire_delay("sleep", "x"))
        self.assertIsNone(await self.power.acquire_delay("shutdown", "x"))
        self.api.user32.ShutdownBlockReasonCreate.assert_not_called()
        await self.power.stop()
        self.api.user32.UnregisterSuspendResumeNotification.assert_called_once()
        self.assertIsNone(self.win.dispatch(self.win.hwnd, win32.WM_POWERBROADCAST, win32.PBT_APMSUSPEND, 0))

    async def test_suspend_blocks_until_handled_then_resume_once(self):
        self.assertEqual(await self.dispatch(win32.WM_POWERBROADCAST, win32.PBT_APMSUSPEND), 1)
        self.assertEqual(self.events, [("sleep", True)])  # done before the window procedure returned
        await self.dispatch(win32.WM_POWERBROADCAST, win32.PBT_APMSUSPEND)  # duplicate: ignored
        await self.dispatch(win32.WM_POWERBROADCAST, win32.PBT_APMRESUMESUSPEND)
        await self.dispatch(win32.WM_POWERBROADCAST, win32.PBT_APMRESUMEAUTOMATIC)  # second resume: ignored
        await asyncio.sleep(0.01)
        self.assertEqual(self.events, [("sleep", True), ("sleep", False)])
        self.assertIsNone(await self.dispatch(win32.WM_POWERBROADCAST, win32.PBT_POWERSETTINGCHANGE, 0))

    async def test_suspend_wait_is_bounded(self):
        release = asyncio.Event()

        async def slow(v):
            await release.wait()

        self.power.on_sleep = slow
        with mock.patch.object(adapters, "SUSPEND_GRACE_S", 0.05), \
                self.assertLogs("lumitron_host.oslayer.windows", "WARNING"):
            self.assertEqual(await self.dispatch(win32.WM_POWERBROADCAST, win32.PBT_APMSUSPEND), 1)
        release.set()

    async def test_blocked_window_thread_still_serves_calls(self):
        """A coroutine run from a blocking handler may need the window thread (call()); the wait pumps it."""
        mw = msgwindow.MessageWindow()
        mw.hwnd = 7
        mw._thread = None
        self.power.window = mw
        done = []

        async def needs_window(v):
            fut = mw.call(lambda: "ran on the window thread")
            done.append(await asyncio.wrap_future(fut))

        self.power.on_sleep = needs_window

        def as_window_thread():
            mw._thread = threading.current_thread()
            return self.power._on_power(7, win32.WM_POWERBROADCAST, win32.PBT_APMSUSPEND, 0)

        mw.ensure_started = lambda timeout=5.0: None
        self.assertEqual(await asyncio.to_thread(as_window_thread), 1)
        self.assertEqual(done, ["ran on the window thread"])

    async def test_query_end_session_runs_shutdown_with_a_block_reason_then_cancel(self):
        self.assertEqual(await self.dispatch(win32.WM_QUERYENDSESSION, 0, 0), 1)
        self.assertEqual(self.events, [("shutdown", True)])
        self.api.user32.ShutdownBlockReasonCreate.assert_called_once()
        self.api.user32.ShutdownBlockReasonDestroy.assert_called_once_with(self.win.hwnd)
        self.assertTrue(await self.power.is_shutting_down())
        self.assertEqual(await self.dispatch(win32.WM_ENDSESSION, 0, 0), 0)  # cancelled
        await asyncio.sleep(0.01)
        self.assertEqual(self.events, [("shutdown", True), ("shutdown", False)])
        self.assertFalse(await self.power.is_shutting_down())
        self.assertEqual(self.stop_requests, [])

    async def test_end_session_stops_the_daemon_and_waits(self):
        await self.dispatch(win32.WM_QUERYENDSESSION, 0, win32.ENDSESSION_LOGOFF)
        self.assertEqual(await self.dispatch(win32.WM_ENDSESSION, 1, win32.ENDSESSION_LOGOFF), 0)
        self.assertEqual(self.stop_requests, [adapters.END_SESSION_WAIT_S])
        self.assertTrue(await self.power.is_shutting_down())

    async def test_restart_manager_close_is_not_a_shutdown(self):
        """The installer (CloseApplications) closes us with ENDSESSION_CLOSEAPP: no TV off, no USB-budget move."""
        self.assertEqual(await self.dispatch(win32.WM_QUERYENDSESSION, 0, win32.ENDSESSION_CLOSEAPP), 1)
        self.assertEqual(await self.dispatch(win32.WM_ENDSESSION, 1, win32.ENDSESSION_CLOSEAPP), 0)
        self.assertEqual(self.events, [])
        self.assertEqual(self.stop_requests, [adapters.END_SESSION_WAIT_S])
        self.assertFalse(await self.power.is_shutting_down())

    async def test_system_metric_counts_as_shutting_down(self):
        self.api.user32.GetSystemMetrics.return_value = 1
        self.assertTrue(await self.power.is_shutting_down())
        self.api.user32.GetSystemMetrics.assert_called_with(win32.SM_SHUTTINGDOWN)


class SessionAndDisplay(Win32Case):
    async def test_lock_unlock(self):
        seen = []

        async def on_change(v):
            seen.append(v)

        mon = adapters.Win32SessionLockMonitor(self.win)
        await mon.start(on_change)
        self.api.wtsapi32.WTSRegisterSessionNotification.assert_called_once_with(
            self.win.hwnd, win32.NOTIFY_FOR_THIS_SESSION)
        await self.dispatch(win32.WM_WTSSESSION_CHANGE, win32.WTS_SESSION_LOCK)
        await self.dispatch(win32.WM_WTSSESSION_CHANGE, 5)  # logon etc.: ignored
        await self.dispatch(win32.WM_WTSSESSION_CHANGE, win32.WTS_SESSION_UNLOCK)
        await asyncio.sleep(0.01)
        self.assertEqual(seen, [True, False])
        await mon.stop()
        self.api.wtsapi32.WTSUnRegisterSessionNotification.assert_called_once_with(self.win.hwnd)

    async def test_lock_registration_retries_early_at_logon(self):
        self.api.wtsapi32.WTSRegisterSessionNotification.side_effect = [0, 0, 1]
        mon = adapters.Win32SessionLockMonitor(self.win)
        mon.REGISTER_RETRY_S = 0
        await mon.start(lambda v: asyncio.sleep(0))
        self.assertFalse(mon._registered)  # start() returned after the first attempt, retries run in background
        self.assertEqual(self.api.wtsapi32.WTSRegisterSessionNotification.call_count, 1)
        self.assertIsNotNone(mon._retry_task)
        await mon._retry_task
        self.assertTrue(mon._registered)
        self.assertEqual(self.api.wtsapi32.WTSRegisterSessionNotification.call_count, 3)

    async def test_lock_registration_does_not_block_start_and_cleans_up_on_failure(self):
        self.api.wtsapi32.WTSRegisterSessionNotification.return_value = 0
        self.api.get_last_error = lambda: 1702
        mon = adapters.Win32SessionLockMonitor(self.win)
        mon.REGISTER_ATTEMPTS = 3
        mon.REGISTER_RETRY_S = 10.0
        await asyncio.wait_for(mon.start(lambda v: asyncio.sleep(0)), 0.5)  # does not sleep 10 s
        self.assertEqual(self.api.wtsapi32.WTSRegisterSessionNotification.call_count, 1)
        self.assertIsNotNone(mon._retry_task)
        await mon.stop()  # cancels background retry promptly
        self.assertIsNone(mon._retry_task)

        # Exhausting all attempts removes the window handler and logs the window-thread error code
        mon2 = adapters.Win32SessionLockMonitor(self.win)
        mon2.REGISTER_ATTEMPTS = 2
        mon2.REGISTER_RETRY_S = 0
        with self.assertLogs("lumitron_host.oslayer.windows", "WARNING") as logs:
            await mon2.start(lambda v: asyncio.sleep(0))
            await mon2._retry_task
        self.assertIn("1702", "\n".join(logs.output))
        self.assertNotIn(mon2._on_session, self.win._handlers[win32.WM_WTSSESSION_CHANGE])

    async def test_display_state_skips_the_initial_state_and_repeats(self):
        seen = []

        async def on_change(v):
            seen.append(v)

        ds = adapters.Win32DisplayState(self.win)
        await ds.start(on_change)
        self.api.user32.RegisterPowerSettingNotification.assert_called_once()
        g = win32.GUID.from_string(win32.GUID_CONSOLE_DISPLAY_STATE)
        bufs = []

        async def send(value):
            buf = ctypes.create_string_buffer(bytes(g) + struct.pack("<II", 4, value))
            bufs.append(buf)
            return await self.dispatch(win32.WM_POWERBROADCAST, win32.PBT_POWERSETTINGCHANGE, ctypes.addressof(buf))

        self.assertEqual(await send(1), 1)  # initial "on" after registering: recorded only
        await send(1)
        await send(0)
        await send(2)
        await send(1)
        await asyncio.sleep(0.01)
        self.assertEqual(seen, ["off", "dimmed", "on"])
        other = ctypes.create_string_buffer(bytes(win32.GUID.from_string(
            "2b84c20e-ad23-4ddf-93db-05ffbd7efca5")) + struct.pack("<II", 4, 0))
        self.assertIsNone(await self.dispatch(win32.WM_POWERBROADCAST, win32.PBT_POWERSETTINGCHANGE,
                                              ctypes.addressof(other)))
        await ds.stop()
        self.api.user32.UnregisterPowerSettingNotification.assert_called_once()


class IdleAndKeepAwake(Win32Case):
    async def test_idle_ms_handles_tick_wrap_and_skew(self):
        def make(now, last):
            def get_last(ptr):
                ctypes.cast(ptr, ctypes.POINTER(win32.LASTINPUTINFO)).contents.dwTime = last
                return 1
            self.api.user32.GetLastInputInfo.side_effect = get_last
            self.api.kernel32.GetTickCount.return_value = now

        make(5000, 1000)
        self.assertEqual(adapters.idle_ms(), 4000)
        make(100, 0xFFFFFF00)  # GetTickCount wrapped after 49.7 days
        self.assertEqual(adapters.idle_ms(), 356)
        make(1000, 1001)  # input stamped a tick ahead
        self.assertEqual(adapters.idle_ms(), 0)
        self.api.user32.GetLastInputInfo.side_effect = None
        self.api.user32.GetLastInputInfo.return_value = 0
        with self.assertRaises(OSError):
            adapters.idle_ms()

    async def test_idle_monitor_fires_idle_then_resume(self):
        samples = iter([0, 500, 1500, None, 2500, 10])
        seen = []

        def idle_ms():
            v = next(samples, 10)
            if v is None:
                raise OSError("secure desktop")
            return v

        async def on_idle():
            seen.append("idle")

        async def on_resume():
            seen.append("resume")
            mon.stop()

        mon = adapters.Win32IdleMonitor(1000, on_idle, on_resume, poll_interval_s=0.001, idle_ms_fn=idle_ms)
        await asyncio.wait_for(mon.run(), 2)
        self.assertEqual(seen, ["idle", "resume"])

    async def test_keep_awake_runs_on_the_window_thread(self):
        ka = adapters.Win32KeepAwake(self.win)
        await ka.inhibit()
        await ka.inhibit()  # once
        await ka.uninhibit()
        await ka.close()
        calls = [c.args[0] for c in self.api.kernel32.SetThreadExecutionState.call_args_list]
        self.assertEqual(calls, [adapters.Win32KeepAwake.FLAGS, win32.ES_CONTINUOUS])
        self.assertEqual(self.win.calls, 2)

    async def test_keep_awake_follows_the_corner_settings(self):
        from lumitron_host.config import CornerConfig

        cfg = CornerConfig()
        ka = adapters.Win32KeepAwake(self.win, cfg)
        self.assertEqual(ka.flags(), adapters.Win32KeepAwake.FLAGS)
        cfg.inhibit_screensaver = False
        self.assertEqual(ka.flags(), win32.ES_CONTINUOUS | win32.ES_SYSTEM_REQUIRED)
        cfg.inhibit_sleep, cfg.inhibit_screensaver = False, True
        self.assertEqual(ka.flags(), win32.ES_CONTINUOUS | win32.ES_DISPLAY_REQUIRED)
        cfg.inhibit_screensaver = False  # switched off: inhibit holds nothing
        await ka.inhibit()
        self.assertFalse(ka.active)
        self.assertEqual(self.api.kernel32.SetThreadExecutionState.call_args_list, [])


class NotifierTests(unittest.IsolatedAsyncioTestCase):
    async def test_toast_with_actions_runs_async_callback_on_the_loop(self):
        shown = []

        class Toaster:
            def build_toast(self, title, body, actions, on_activated):
                return SimpleNamespace(title=title, actions=actions, on_activated=on_activated)

            def show_toast(self, toast):
                shown.append(toast)

        n = adapters.Win32Notifier(toaster_factory=Toaster)
        got = []
        loop_thread = threading.current_thread()

        async def on_action(aid):
            got.append((aid, threading.current_thread() is loop_thread))

        self.assertTrue(await n.notify("Update", "v2", [("update_now", "Update now")], on_action))
        self.assertEqual(shown[0].actions, [("update_now", "Update now")])
        # WinRT calls back on its own thread: a body click (no arguments), an unknown id, then the button
        t = threading.Thread(target=lambda: [shown[0].on_activated(SimpleNamespace(arguments=a))
                                             for a in (None, "bogus", "update_now")])
        t.start()
        t.join()
        for _ in range(50):
            if got:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(got, [("update_now", True)])

    async def test_sync_callback_and_toast_refs_are_kept(self):
        class Toaster:
            build_toast = staticmethod(lambda t, b, a, cb: SimpleNamespace(cb=cb))
            show_toast = staticmethod(lambda toast: None)

        n = adapters.Win32Notifier(toaster_factory=Toaster)
        got = []
        for i in range(n.KEEP_TOASTS + 3):
            await n.notify("t", "b", [("x", "X")], got.append)
        self.assertEqual(len(n._live), n.KEEP_TOASTS)
        n._live[-1].cb(SimpleNamespace(arguments="x"))
        await asyncio.sleep(0.01)
        self.assertEqual(got, ["x"])

    async def test_fallback_then_false(self):
        def broken():
            raise ImportError("no windows_toasts")

        n = adapters.Win32Notifier(toaster_factory=broken)
        self.assertFalse(await n.notify("t", "b"))
        calls = []
        n.set_fallback(lambda *a: calls.append(a) or True)
        self.assertTrue(await n.notify("t", "b", [("a", "A")], None))
        self.assertEqual(calls[0][:3], ("t", "b", [("a", "A")]))
        n.stop()
        self.assertFalse(await n.notify("t", "b"))

    async def test_failing_toast_uses_the_fallback(self):
        class Toaster:
            build_toast = staticmethod(lambda *a: object())

            def show_toast(self, toast):
                raise OSError("WinRT said no")

        n = adapters.Win32Notifier(toaster_factory=Toaster)
        n.set_fallback(lambda *a: True)
        self.assertTrue(await n.notify("t", "b"))

    async def test_layer_hands_out_one_notifier(self):
        layer = WindowsLayer(FakeWindow())
        self.assertIs(layer.notifier(), layer.notifier())


class FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = KEY_SET_VALUE = 0
    REG_SZ = 1

    def __init__(self):
        self.values = {}

    class _Key:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def OpenKey(self, root, path, res, access):
        return self._Key(path)

    def CreateKeyEx(self, root, path, res, access):
        return self._Key(path)

    def QueryValueEx(self, key, name):
        try:
            return self.values[(key.path, name)], self.REG_SZ
        except KeyError:
            raise FileNotFoundError(name) from None

    def SetValueEx(self, key, name, res, typ, value):
        self.values[(key.path, name)] = value

    def DeleteValue(self, key, name):
        try:
            del self.values[(key.path, name)]
        except KeyError:
            raise FileNotFoundError(name) from None


class AutostartTests(unittest.TestCase):
    def make(self, running=False):
        self.reg = FakeWinreg()
        self.popen = mock.Mock()
        exe = r"C:\Users\Jo Doe\AppData\Local\Programs\Lumitron\Lumitron.exe"
        return adapters.RegistryRunAutostart(self.reg, [exe], self.popen, is_running=lambda: running)

    def test_enable_quotes_path_and_starts_detached(self):
        a = self.make()
        self.assertFalse(a.is_enabled())
        msg = a.enable(start_now=True)
        value = self.reg.values[(adapters.RUN_KEY, adapters.RUN_VALUE)]
        self.assertEqual(value, r'"C:\Users\Jo Doe\AppData\Local\Programs\Lumitron\Lumitron.exe"')
        self.assertTrue(a.is_enabled())
        self.assertIn("started", msg)
        flags = self.popen.call_args.kwargs["creationflags"]
        self.assertTrue(flags & win32.CREATE_NO_WINDOW and flags & win32.CREATE_NEW_PROCESS_GROUP)
        self.assertFalse(flags & 0x00000008, "DETACHED_PROCESS and CREATE_NO_WINDOW are exclusive")

    def test_enable_without_start_and_already_running(self):
        a = self.make(running=True)
        self.assertIn("already running", a.enable(start_now=True))
        a.enable(start_now=False)
        self.popen.assert_not_called()

    def test_foreign_value_is_not_ours_and_disable_is_idempotent(self):
        a = self.make()
        self.reg.values[(adapters.RUN_KEY, adapters.RUN_VALUE)] = r'"C:\elsewhere\Lumitron.exe"'
        self.assertFalse(a.is_enabled())
        a.disable()
        a.disable()
        self.assertEqual(self.reg.values, {})

    def test_installer_written_value_matches(self):
        a = self.make()
        exe = a.command[0]
        self.reg.values[(adapters.RUN_KEY, adapters.RUN_VALUE)] = f'"{exe.upper()}"'  # Inno Setup, other case
        self.assertEqual(a.is_enabled(), WINDOWS)  # case-insensitive paths are a Windows rule (os.path.normcase)

    def test_non_spaced_path_matches_inno_quoting_and_unquoted(self):
        reg = FakeWinreg()
        exe = r"C:\Users\Alice\AppData\Local\Programs\Lumitron\Lumitron.exe"
        a = adapters.RegistryRunAutostart(reg, [exe], mock.Mock(), is_running=lambda: False)
        self.assertEqual(a.command_line(), f'"{exe}"')
        reg.values[(adapters.RUN_KEY, adapters.RUN_VALUE)] = f'"{exe}"'  # Inno Setup quotes unconditionally
        self.assertTrue(a.is_enabled())
        reg.values[(adapters.RUN_KEY, adapters.RUN_VALUE)] = exe  # unquoted value still recognized
        self.assertTrue(a.is_enabled())
        a.enable(start_now=False)
        self.assertEqual(reg.values[(adapters.RUN_KEY, adapters.RUN_VALUE)], f'"{exe}"')

    def test_source_install_command(self):
        with mock.patch.object(sys, "frozen", False, create=True):
            cmd = adapters.app_command()
        self.assertEqual(cmd[1:], ["-m", "lumitron_host.cli", "daemon"])
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertEqual(adapters.app_command(), [sys.executable])


class LanAndWindows(Win32Case):
    def test_neighbour_ips_from_ipnet_table(self):
        rows = [("192.168.1.20", 3), ("192.168.1.21", 4), ("192.168.1.22", 2), ("224.0.0.22", 4),
                ("192.168.1.255", 4), ("169.254.3.4", 3), ("127.0.0.1", 4), ("192.168.1.20", 3)]
        buf = struct.pack("<I", len(rows))
        for ip, typ in rows:
            row = win32.MIB_IPNETROW()
            row.dwAddr = struct.unpack("<I", socket.inet_aton(ip))[0]
            row.dwType = typ
            buf += bytes(row)
        lan = adapters.Win32Lan(table_fn=lambda: buf)
        self.assertEqual(lan.neighbour_ips(), ["192.168.1.20", "192.168.1.21"])
        self.assertEqual(adapters.Win32Lan(table_fn=lambda: b"").neighbour_ips(), [])

    def test_find_window_matches_visible_exact_caption_and_pid(self):
        windows = {1: ("Lumitron", True, 10), 2: ("Lumitron", False, 20), 3: ("Lumitron", True, 20),
                   4: ("Lumitron Manager", True, 20)}
        u = self.api.user32

        def enum(cb, lp):  # EnumWindows stops when the callback returns 0
            for h in windows:
                if not cb(h, lp):
                    break
            return 1

        u.EnumWindows.side_effect = enum
        u.IsWindowVisible.side_effect = lambda h: windows[h][1]
        u.GetWindowTextLengthW.side_effect = lambda h: len(windows[h][0])

        def text(h, buf, n):
            buf.value = windows[h][0]
            return len(windows[h][0])

        u.GetWindowTextW.side_effect = text

        def owner(h, ptr):
            ctypes.cast(ptr, ctypes.POINTER(ctypes.c_ulong)).contents.value = windows[h][2]
            return 1

        u.GetWindowThreadProcessId.side_effect = owner

        self.assertEqual(adapters.find_window("Lumitron"), 1)
        self.assertEqual(adapters.find_window("Lumitron", pid=20), 3)
        self.assertIsNone(adapters.find_window("Lumitron", pid=99))
        u.IsIconic.return_value = 1
        self.assertTrue(adapters.activate_window("Lumitron", pid=20))
        u.ShowWindow.assert_called_once_with(3, win32.SW_RESTORE)
        u.SetForegroundWindow.assert_called_with(3)

    async def test_wait_for_pointer_activity(self):
        samples = iter([(0, 0, False), OSError(), (500, 500, False), (502, 503, False), (510, 509, False)])

        def sample():
            v = next(samples)
            if isinstance(v, Exception):
                raise v
            return v

        # (0,0) baseline, secure desktop resets it, (500,500) is the new baseline: 5 px is not enough, 19 px is
        self.assertTrue(await adapters.wait_for_pointer_activity(12, 0, sample))
        clicks = iter([(0, 0, False), (0, 0, True)])
        self.assertTrue(await adapters.wait_for_pointer_activity(12, 0, lambda: next(clicks)))


class LayerLifecycle(Win32Case):
    async def test_start_failure_falls_back_to_null_adapters(self):
        class Broken(FakeWindow):
            def ensure_started(self, timeout=5.0):
                raise OSError("no desktop")

        layer = WindowsLayer(Broken())
        with self.assertLogs("lumitron_host.oslayer.windows", "ERROR"):
            await layer.start()
        self.assertFalse(layer.power_events().supported)
        self.assertFalse(layer.lock_monitor().supported)
        self.assertFalse(layer.display_state().supported)

    async def test_end_session_waits_for_close(self):
        layer = WindowsLayer(self.win)
        await layer.start()
        loop = asyncio.get_running_loop()
        stopped = asyncio.Event()
        layer.install_stop_handler(loop, stopped.set)

        async def daemon():
            await stopped.wait()
            await layer.close()

        task = asyncio.create_task(daemon())
        self.assertTrue(await asyncio.to_thread(layer.request_stop_and_wait, 2.0))
        await task
        self.assertIsNone(self.win.hwnd)

    async def test_end_session_wait_is_bounded(self):
        layer = WindowsLayer(self.win)
        layer.install_stop_handler(asyncio.get_running_loop(), lambda: None)
        with self.assertLogs("lumitron_host.oslayer.windows", "WARNING"):
            self.assertFalse(await asyncio.to_thread(layer.request_stop_and_wait, 0.05))

    async def test_double_install_stop_handler_unregisters_previous_and_clears_on_fail(self):
        self.api.kernel32.GetConsoleWindow.return_value = 1
        self.api.kernel32.SetConsoleCtrlHandler.return_value = 1
        layer = WindowsLayer(self.win)
        loop = asyncio.get_running_loop()
        layer.install_stop_handler(loop, lambda: None)
        first = layer._console_handler
        self.assertIsNotNone(first)
        layer.install_stop_handler(loop, lambda: None)
        second = layer._console_handler
        self.assertIsNotNone(second)
        self.assertIsNot(first, second)
        calls = self.api.kernel32.SetConsoleCtrlHandler.call_args_list
        self.assertEqual(calls, [mock.call(first, True), mock.call(first, False), mock.call(second, True)])
        # Failure to register clears _console_handler instead of holding an unregistered callback
        self.api.kernel32.SetConsoleCtrlHandler.side_effect = [1, 0]  # unregister second succeeds, register third fails
        layer.install_stop_handler(loop, lambda: None)
        self.assertIsNone(layer._console_handler)

    def test_register_aumid_hkey_writes_display_name(self):
        reg = FakeWinreg()
        adapters.register_aumid_hkey(reg)
        self.assertEqual(reg.values[(rf"Software\Classes\AppUserModelId\{adapters.AUMID}", "DisplayName")], "Lumitron")

    async def test_schedule_logs_exceptions_and_closes_coroutine_on_closed_loop(self):
        loop = asyncio.get_running_loop()

        async def boom():
            raise RuntimeError("callback boom")

        with self.assertLogs("lumitron_host.oslayer.windows", "ERROR") as logs:
            adapters._schedule(loop, boom)
            for _ in range(100):  # the error is logged from a future's done callback: wait for it, up to 1 s
                await asyncio.sleep(0.01)
                if logs.output:
                    break
        self.assertIn("callback boom", "\n".join(logs.output))

        # Loop-close race: run_coroutine_threadsafe raises RuntimeError -> coroutine must be closed
        fake_loop = mock.Mock()
        fake_loop.is_closed.return_value = False
        created = []

        async def work():
            return None

        def factory():
            c = work()
            created.append(c)
            return c

        with mock.patch("asyncio.run_coroutine_threadsafe", side_effect=RuntimeError("loop closed")):
            adapters._schedule(fake_loop, factory)
            adapters._run_blocking(fake_loop, factory, 1.0, "test")
        self.assertEqual(len(created), 2)
        for coro in created:
            self.assertIsNone(coro.cr_frame)


class CaptureTests(unittest.IsolatedAsyncioTestCase):
    def test_bgra_to_rgb(self):
        self.assertEqual(capture.bgra_to_rgb(bytes([1, 2, 3, 255, 4, 5, 6, 255]), 2, 1), bytes([3, 2, 1, 6, 5, 4]))
        with self.assertRaises(ValueError):
            capture.bgra_to_rgb(b"\x00" * 4, 2, 1)

    async def test_grabs_region_on_one_thread(self):
        threads = set()

        class Shot:
            width, height, rgb = 2, 1, b"\x01\x02\x03\x04\x05\x06"

        class Sct:
            def grab(self, mon):
                threads.add(threading.current_thread().name)
                self.mon = mon
                return Shot()

            def close(self):
                threads.add("closed")

        sct = Sct()
        cap = capture.Win32ScreenCapture(mss_factory=lambda: sct, dpi_aware=lambda: True)
        self.assertIsNone(await cap.frame())
        await cap.start((-1920, 0, 2, 1))  # a monitor left of the primary
        self.assertEqual(await cap.frame(), (2, 1, b"\x01\x02\x03\x04\x05\x06"))
        self.assertEqual(sct.mon, {"left": -1920, "top": 0, "width": 2, "height": 1})
        await cap.frame()
        await cap.stop()
        self.assertEqual(len(threads - {"closed"}), 1)
        self.assertIn("closed", threads)
        with self.assertRaises(ValueError):
            await cap.start((0, 0, 0, 5))

    async def test_start_failure_recovers_on_retry(self):
        attempts = 0

        class Shot:
            width, height, rgb = 1, 1, b"\xaa\xbb\xcc"

        class Sct:
            def grab(self, mon):
                return Shot()

            def close(self):
                pass

        def flaky_mss():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("mss init failed")
            return Sct()

        cap = capture.Win32ScreenCapture(mss_factory=flaky_mss, dpi_aware=lambda: True)
        with self.assertRaises(RuntimeError):
            await cap.start((0, 0, 1, 1))
        self.assertIsNone(cap._pool)
        self.assertIsNone(await cap.frame())

        await cap.start((0, 0, 1, 1))
        self.assertIsNotNone(cap._pool)
        self.assertEqual(await cap.frame(), (1, 1, b"\xaa\xbb\xcc"))
        await cap.stop()


class RawMouseDecoderTests(unittest.TestCase):
    def test_relative_motion_passes_through(self):
        d = rawmouse.RawMouseDecoder(metrics=lambda i: 1000)
        self.assertEqual(d.decode(0, 0, 0, 5, -3), (5, -3, 0, []))

    def test_absolute_motion_becomes_pixel_deltas(self):
        sizes = {win32.SM_CXVIRTUALSCREEN: 3841, win32.SM_CYVIRTUALSCREEN: 1081, win32.SM_CXSCREEN: 1921,
                 win32.SM_CYSCREEN: 1081}
        d = rawmouse.RawMouseDecoder(metrics=sizes.__getitem__)
        virt = win32.MOUSE_MOVE_ABSOLUTE | win32.MOUSE_VIRTUAL_DESKTOP
        self.assertEqual(d.decode(virt, 0, 0, 0, 0)[:2], (0, 0))           # first report: a baseline only
        self.assertEqual(d.decode(virt, 0, 0, 65535, 32768)[:2], (3840, 540))
        self.assertEqual(d.decode(win32.MOUSE_MOVE_ABSOLUTE, 0, 0, 65535, 32768)[:2], (-1920, 0))  # primary only
        d.reset()
        self.assertEqual(d.decode(virt, 0, 0, 100, 100)[:2], (0, 0))

    def test_wheel_is_signed_and_adds_up_high_resolution_steps(self):
        d = rawmouse.RawMouseDecoder(metrics=lambda i: 1)
        self.assertEqual(d.decode(0, win32.RI_MOUSE_WHEEL, 120, 0, 0)[2], 1)
        self.assertEqual(d.decode(0, win32.RI_MOUSE_WHEEL, 0x10000 - 240, 0, 0)[2], -2)
        self.assertEqual([d.decode(0, win32.RI_MOUSE_WHEEL, 40, 0, 0)[2] for _ in range(3)], [0, 0, 1])

    def test_buttons_map_to_scene_bits_in_order(self):
        d = rawmouse.RawMouseDecoder(metrics=lambda i: 1)
        flags = (win32.RI_MOUSE_LEFT_BUTTON_DOWN | win32.RI_MOUSE_LEFT_BUTTON_UP | win32.RI_MOUSE_RIGHT_BUTTON_UP
                 | win32.RI_MOUSE_BUTTON_4_DOWN | win32.RI_MOUSE_BUTTON_5_UP | win32.RI_MOUSE_MIDDLE_BUTTON_DOWN)
        self.assertEqual(d.decode(0, flags, 0, 0, 0)[3],
                         [(1, True), (1, False), (2, False), (4, True), (8, True), (16, False)])


class RawMouseTrackerTests(Win32Case):
    async def asyncSetUp(self):
        self.rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rx.bind(("127.0.0.1", 0))
        self.rx.settimeout(2.0)
        self.addCleanup(self.rx.close)
        self.cfg = MouseConfig(enabled=False, target_host="127.0.0.1", udp_port=self.rx.getsockname()[1], hz=120,
                               send_localhost=False)
        self.reports: list[win32.RAWINPUT_MOUSE] = []

        def get_raw_input_data(_h, cmd, addr, _psize, hdr):
            self.assertEqual((cmd, hdr), (win32.RID_INPUT, ctypes.sizeof(win32.RAWINPUTHEADER)))
            src = self.reports.pop(0)
            ctypes.memmove(addr, ctypes.addressof(src), ctypes.sizeof(src))
            return ctypes.sizeof(src)

        def get_device_list(arr, pn, _cb):
            if arr is None:
                pn.contents.value = 2
                return 0
            arr[0].dwType, arr[1].dwType = win32.RIM_TYPEMOUSE, 1  # a mouse and a keyboard
            return 2

        self.api.user32.GetRawInputData.side_effect = get_raw_input_data
        self.api.user32.GetRawInputDeviceList.side_effect = get_device_list
        self.api.user32.RegisterRawInputDevices.return_value = 1
        self.tracker = rawmouse.RawInputMouseTracker(self.cfg, self.win, lambda: [],
                                                     rawmouse.RawMouseDecoder(metrics=lambda i: 1000))
        self.addAsyncCleanup(self.tracker.stop)

    async def send(self, flags=0, buttons=0, data=0, x=0, y=0, dw_type=win32.RIM_TYPEMOUSE):
        r = win32.RAWINPUT_MOUSE()
        r.header.dwType = dw_type
        r.mouse.usFlags, r.mouse.usButtonFlags, r.mouse.usButtonData = flags, buttons, data
        r.mouse.lLastX, r.mouse.lLastY = x, y
        self.reports.append(r)
        self.assertIsNone(await self.dispatch(win32.WM_INPUT, 0, 0xBEEF))  # DefWindowProc still runs

    async def recv(self):
        while True:  # the target also gets BPING probes
            data, _ = await asyncio.to_thread(self.rx.recvfrom, 64)
            if not data.startswith(b"BPING"):
                return data.decode().split()

    def registrations(self):
        out = []
        for call in self.api.user32.RegisterRawInputDevices.call_args_list:
            dev = call.args[0].contents
            out.append((dev.usUsagePage, dev.usUsage, dev.dwFlags, dev.hwndTarget))
        return out

    async def test_enable_registers_and_streams_motion_and_clicks(self):
        state = await self.tracker.set_enabled(True)
        self.assertEqual(self.registrations(), [(1, 2, win32.RIDEV_INPUTSINK, self.win.hwnd)])
        self.assertTrue(state["active"])
        self.assertEqual((state["device_count"], state["error"]), (1, ""))

        await self.send(x=3, y=4)
        await self.send(x=-1, y=1)
        total = [0, 0]
        while total != [2, 5]:  # the first report goes out at once, the rest within 1/hz
            pkt = await self.recv()
            self.assertEqual(pkt[3:], ["0", "0", "0"])
            total = [total[0] + int(pkt[1]), total[1] + int(pkt[2])]

        # a press and release reported together still reach the panel as a click
        await self.send(buttons=win32.RI_MOUSE_LEFT_BUTTON_DOWN | win32.RI_MOUSE_LEFT_BUTTON_UP)
        self.assertEqual(await self.recv(), ["M", "0", "0", "0", "0", "1"])
        await self.send(buttons=win32.RI_MOUSE_RIGHT_BUTTON_DOWN | win32.RI_MOUSE_WHEEL, data=120)
        self.assertEqual(await self.recv(), ["M", "0", "0", "1", "2", "2"])
        await self.send(dw_type=1, x=50)  # not a mouse report: ignored
        self.assertEqual(self.tracker._take_pending()[:2], (0, 0))

    async def test_pause_drops_input_and_disable_unregisters(self):
        await self.tracker.set_enabled(True)
        self.tracker.set_paused(True)
        await self.send(x=10)
        self.assertFalse(self.api.user32.GetRawInputData.called)
        self.assertFalse(self.tracker.get_state()["active"])
        self.tracker.set_paused(False)

        state = await self.tracker.set_enabled(False)
        self.assertEqual(self.registrations()[-1], (1, 2, win32.RIDEV_REMOVE, None))
        self.assertEqual((state["enabled"], state["device_count"]), (False, 0))
        await self.send(x=10)
        self.assertFalse(self.api.user32.GetRawInputData.called)

    async def test_registration_failure_is_reported(self):
        self.api.user32.RegisterRawInputDevices.return_value = 0
        self.api.get_last_error = lambda: 87
        state = await self.tracker.set_enabled(True)
        self.assertFalse(state["active"])
        self.assertIn("RegisterRawInputDevices failed (87)", state["error"])
        self.api.user32.RegisterRawInputDevices.return_value = 1
        await self.tracker._inputs_attach()  # the rescan retries
        self.assertTrue(self.tracker.get_state()["active"])

    async def test_scope_sends_only_to_the_paired_panel_and_never_probes(self):
        self.cfg.target_host = "auto"
        scope = {"127.0.0.1"}
        self.tracker.set_scope(lambda: scope)
        sent = []
        await self.tracker.set_enabled(True)
        real_sendto = self.tracker._sock.sendto
        self.tracker._sock = mock.Mock(wraps=self.tracker._sock)
        self.tracker._sock.sendto.side_effect = lambda data, addr: (sent.append((data, addr)), real_sendto(data, addr))
        await self.send(x=7)
        self.assertEqual(await self.recv(), ["M", "7", "0", "0", "0", "0"])
        self.assertEqual(self.tracker.get_state()["peers"], ["127.0.0.1"])
        scope = set()  # panel lost: send nowhere, and do not go looking for other PCs' panels
        sent.clear()
        await self.send(x=7)
        await asyncio.sleep(0.05)
        self.tracker._probe_peers(force=True)
        self.assertEqual(sent, [])
        self.assertIsNone(self.tracker._sweep_task)

    async def test_layer_hands_out_the_raw_input_tracker(self):
        layer = WindowsLayer(self.win)
        self.assertIsInstance(layer.pointer_tracker(MouseConfig()), rawmouse.RawInputMouseTracker)
        layer.window_failed = "no window"
        self.assertFalse(layer.pointer_tracker(MouseConfig()).get_state()["available"])


# --------------------------------------------------------------------------- real Win32 (windows-latest)


@windows_only
class RealWin32(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        win32.set_api(None)

    def test_message_window_starts_calls_and_stops(self):
        mw = msgwindow.MessageWindow()
        mw.ensure_started()
        self.assertTrue(mw.running and mw.hwnd)
        self.assertEqual(mw.call_sync(lambda: threading.current_thread().name), "lumitron-win32-window")
        mw.stop()
        self.assertFalse(mw.running)
        mw2 = msgwindow.MessageWindow()  # a second window in the same process (class names are unique)
        mw2.ensure_started()
        mw2.stop()

    async def test_raw_input_mouse_registers_on_a_real_window(self):
        mw = msgwindow.MessageWindow()
        mw.ensure_started()
        self.addCleanup(mw.stop)
        cfg = MouseConfig(enabled=False, target_host="127.0.0.1", udp_port=9, send_localhost=False)
        tracker = rawmouse.RawInputMouseTracker(cfg, mw, lambda: [])
        state = await tracker.set_enabled(True)
        try:
            self.assertEqual(state["error"] if not tracker._registered else "", "")
            self.assertGreaterEqual(rawmouse.RawInputMouseTracker.count_mice(), 0)
        finally:
            state = await tracker.set_enabled(False)
        self.assertFalse(tracker._registered)

    def test_idle_and_metrics(self):
        try:
            ms = adapters.idle_ms()
        except OSError:
            self.skipTest("no interactive desktop")
        self.assertGreaterEqual(ms, 0)
        self.assertLess(ms, 0x80000000)

    async def test_layer_lifecycle_keep_awake_and_registrations(self):
        layer = WindowsLayer()
        await layer.start()
        try:
            self.assertIsNone(layer.window_failed)
            ka = layer.keep_awake(SimpleNamespace())
            await ka.inhibit()
            await ka.uninhibit()

            async def noop(*a):
                pass

            power = layer.power_events()
            await power.start(noop, noop)
            lock = layer.lock_monitor()
            await lock.start(noop)
            ds = layer.display_state()
            await ds.start(noop)
            for obj in (ds, lock, power):
                await obj.stop()
        finally:
            await layer.close()

    async def test_activate_missing_window(self):
        self.assertFalse(await WindowsLayer().activate_window("Lumitron test window that does not exist"))

    def test_neighbour_table_reads(self):
        self.assertIsInstance(adapters.Win32Lan().neighbour_ips(), list)

    def test_autostart_round_trip_in_a_test_value(self):
        import winreg

        with mock.patch.object(adapters, "RUN_VALUE", "LumitronCITest"):
            a = adapters.RegistryRunAutostart(command=[r"C:\nowhere\Lumitron Test.exe"], is_running=lambda: False)
            try:
                a.enable(start_now=False)
                self.assertTrue(a.is_enabled())
            finally:
                a.disable()
            self.assertFalse(a.is_enabled())
        self.assertTrue(winreg)

    async def test_capture_small_region(self):
        cap = capture.Win32ScreenCapture()
        try:
            await cap.start((0, 0, 16, 16))
            frame = await cap.frame()
        finally:
            await cap.stop()
        if frame is None:
            self.skipTest("no desktop to capture")
        self.assertEqual(frame[:2], (16, 16))
        self.assertEqual(len(frame[2]), 16 * 16 * 3)

    def test_paths_are_under_the_user_profile(self):
        p = oslayer.current().paths
        self.assertEqual(p.config_dir.name, "Lumitron")
        self.assertIn("AppData", str(p.config_dir))


if __name__ == "__main__":
    unittest.main()
