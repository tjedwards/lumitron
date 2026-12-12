"""Windows adapters for the OS-layer interfaces (``oslayer/base.py``).

All of them share one ``MessageWindow`` (hidden top-level window + its thread). Events reach the asyncio loop
captured in ``start()`` with ``call_soon_threadsafe`` / ``run_coroutine_threadsafe``. Sleep and session-end grace
only lasts while the window procedure has not returned, so those handlers block on the coroutine (bounded).

Win32 is reached only through ``win32.api()``; nothing here imports a Windows-only module at import time.
"""

from __future__ import annotations

import asyncio
import ctypes
import inspect
import ipaddress
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from ..base import (
    ActionCallback,
    Autostart,
    BoolHandler,
    DelayKind,
    DelayLock,
    DisplayState,
    DisplayStateEvents,
    IdleMonitor,
    KeepAwake,
    LanDiscovery,
    NoArgHandler,
    Notifier,
    PowerEvents,
    ScreenLockMonitor,
)
from . import win32
from .msgwindow import MessageWindow

logger = logging.getLogger("lumitron_host.oslayer.windows")

SUSPEND_GRACE_S = 1.8      # PBT_APMSUSPEND: Windows waits ~2 s for the window procedure
QUERY_END_GRACE_S = 4.0    # WM_QUERYENDSESSION: the shutdown UI appears after ~5 s
END_SESSION_WAIT_S = 4.5   # WM_ENDSESSION(TRUE): the process may be killed once we return
AUMID = "Lumitron.App"


def _wait(fut: Any, timeout: float, what: str) -> None:
    try:
        fut.result(timeout)
    except TimeoutError:
        logger.warning("%s did not finish within %.1f s", what, timeout)
    except Exception as e:  # noqa: BLE001 - concurrent.futures.TimeoutError is TimeoutError on 3.11+
        logger.warning("%s failed: %s", what, e)


def _run_blocking(loop: asyncio.AbstractEventLoop | None, coro_fn: Callable[[], Awaitable[None]],
                  timeout: float, what: str, window: MessageWindow | None = None) -> None:
    """Run a coroutine on ``loop`` from the window thread and wait for it (bounded).

    While waiting it keeps running ``window.call()`` requests (they need this very thread), so a coroutine that
    touches the window (a delay lock, keep-awake) cannot deadlock against the blocked window procedure.
    """
    if loop is None or loop.is_closed():
        return
    coro = coro_fn()
    try:
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
    except RuntimeError:
        if inspect.iscoroutine(coro):
            coro.close()
        return
    if window is None:
        _wait(fut, timeout, what)
        return
    deadline = time.monotonic() + timeout
    while not fut.done():
        window.drain_calls()
        left = deadline - time.monotonic()
        if left <= 0:
            break
        try:
            fut.result(min(0.02, left))
        except Exception:  # noqa: BLE001 - timeout slice, or the coroutine failed (reported below)
            pass
    window.drain_calls()
    _wait(fut, 0, what)


def _log_future_error(fut: Any) -> None:
    if fut.cancelled():
        return
    try:
        exc = fut.exception()
    except Exception:  # noqa: BLE001
        return
    if exc is not None:
        logger.error("Windows callback failed", exc_info=exc)


def _schedule(loop: asyncio.AbstractEventLoop | None, coro_fn: Callable[[], Awaitable[None]]) -> None:
    """Fire-and-forget a coroutine on ``loop`` from another thread."""
    if loop is None or loop.is_closed():
        return
    coro = coro_fn()
    try:
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
    except RuntimeError:
        if inspect.iscoroutine(coro):
            coro.close()
        return
    fut.add_done_callback(_log_future_error)


# --------------------------------------------------------------------------- power


class Win32PowerEvents(PowerEvents):
    """Sleep/resume: ``WM_POWERBROADCAST`` after ``RegisterSuspendResumeNotification`` (which also delivers Modern
    Standby / S0ix entry and exit): ``PBT_APMSUSPEND`` -> on_sleep(True), blocking the window procedure while it runs
    (the grace lasts only that long); ``PBT_APMRESUMEAUTOMATIC`` / ``PBT_APMRESUMESUSPEND`` -> on_sleep(False), once.

    Shutdown/logoff: ``WM_QUERYENDSESSION`` -> on_shutdown(True), with ``ShutdownBlockReasonCreate`` held only
    while it runs; ``WM_ENDSESSION`` FALSE -> on_shutdown(False), TRUE -> the daemon's stop callback (no SIGTERM
    follows on Windows), waiting for it. ``ENDSESSION_CLOSEAPP`` (Restart Manager, e.g. the installer closing us) is
    not a shutdown: it only stops the daemon.

    ``acquire_delay`` returns None for both kinds: a block reason held for the daemon's lifetime (the logind
    delay-inhibitor model) is exactly what Windows asks apps not to do; the window procedure's own grace is the delay.
    """

    supported = True

    def __init__(self, window: MessageWindow, request_stop: Callable[[float], Any] | None = None):
        self.window = window
        self.request_stop = request_stop  # stop the daemon and wait up to N s (WindowsLayer.request_stop_and_wait)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.on_sleep: BoolHandler | None = None
        self.on_shutdown: BoolHandler | None = None
        self.suspended = False
        self.ending_session = False
        self._srn_handle: int | None = None
        self._started = False

    async def start(self, on_sleep: BoolHandler, on_shutdown: BoolHandler) -> None:
        self.loop = asyncio.get_running_loop()
        self.on_sleep, self.on_shutdown = on_sleep, on_shutdown
        self.window.ensure_started()
        self.window.add_handler(win32.WM_POWERBROADCAST, self._on_power)
        self.window.add_handler(win32.WM_QUERYENDSESSION, self._on_query_end)
        self.window.add_handler(win32.WM_ENDSESSION, self._on_end)
        self._started = True

        def register() -> tuple[Any, int]:
            a = win32.api()
            h = a.user32.RegisterSuspendResumeNotification(self.window.hwnd,
                                                           win32.DEVICE_NOTIFY_WINDOW_HANDLE)
            return h, (0 if h else a.get_last_error())

        try:
            handle, err = await asyncio.wrap_future(self.window.call(register))
            self._srn_handle = handle or None
        except Exception as e:  # noqa: BLE001
            logger.error("RegisterSuspendResumeNotification failed: %s", e)
            return
        if not self._srn_handle:
            # Plain S3 sleep still reaches a top-level window; Modern Standby may not
            logger.error("RegisterSuspendResumeNotification failed (%s)", err)

    async def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        self.window.remove_handler(win32.WM_POWERBROADCAST, self._on_power)
        self.window.remove_handler(win32.WM_QUERYENDSESSION, self._on_query_end)
        self.window.remove_handler(win32.WM_ENDSESSION, self._on_end)
        h, self._srn_handle = self._srn_handle, None
        if h and self.window.running:
            try:
                await asyncio.wrap_future(self.window.call(
                    lambda: win32.api().user32.UnregisterSuspendResumeNotification(h)))
            except Exception:  # noqa: BLE001 - destroying the window drops it anyway
                pass

    # -- window thread
    def _on_power(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int | None:
        if wparam == win32.PBT_APMSUSPEND:
            if not self.suspended and self.on_sleep is not None:
                self.suspended = True
                cb = self.on_sleep
                _run_blocking(self.loop, lambda: cb(True), SUSPEND_GRACE_S, "Suspend handling", self.window)
            return 1
        if wparam in (win32.PBT_APMRESUMEAUTOMATIC, win32.PBT_APMRESUMESUSPEND):
            if self.suspended and self.on_sleep is not None:
                self.suspended = False
                cb = self.on_sleep
                _schedule(self.loop, lambda: cb(False))
            return 1
        return None  # PBT_POWERSETTINGCHANGE etc.: other handlers / DefWindowProc

    @staticmethod
    def _closeapp_only(lparam: int) -> bool:
        """Restart Manager asked just us to close (installer, updater); the session is not ending."""
        return bool(lparam & win32.ENDSESSION_CLOSEAPP) and not lparam & win32.ENDSESSION_LOGOFF

    def _on_query_end(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if self._closeapp_only(lparam):
            return 1
        if not self.ending_session and self.on_shutdown is not None:
            self.ending_session = True
            cb = self.on_shutdown
            u = win32.api().user32
            blocked = bool(u.ShutdownBlockReasonCreate(hwnd, "Putting the Lumitron panel on USB power"))
            try:
                _run_blocking(self.loop, lambda: cb(True), QUERY_END_GRACE_S, "Shutdown handling", self.window)
            finally:
                if blocked:
                    u.ShutdownBlockReasonDestroy(hwnd)
        return 1  # never veto

    def _on_end(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if not wparam:  # the session is not ending after all
            if self.ending_session and self.on_shutdown is not None:
                self.ending_session = False
                cb = self.on_shutdown
                _schedule(self.loop, lambda: cb(False))
            return 0
        if not self._closeapp_only(lparam):
            self.ending_session = True
        if self.request_stop is not None:
            self.request_stop(END_SESSION_WAIT_S)
        return 0

    async def acquire_delay(self, kind: DelayKind, why: str) -> DelayLock | None:
        return None

    async def is_shutting_down(self) -> bool:
        if self.ending_session:
            return True
        try:
            return bool(win32.api().user32.GetSystemMetrics(win32.SM_SHUTTINGDOWN))
        except Exception:  # noqa: BLE001
            return False


class Win32SessionLockMonitor(ScreenLockMonitor):
    """``WTSRegisterSessionNotification(hwnd, NOTIFY_FOR_THIS_SESSION)``; ``WM_WTSSESSION_CHANGE`` with
    ``WTS_SESSION_LOCK`` / ``WTS_SESSION_UNLOCK``. Unregistered with ``WTSUnRegisterSessionNotification``."""

    supported = True
    REGISTER_ATTEMPTS = 5
    REGISTER_RETRY_S = 2.0

    def __init__(self, window: MessageWindow):
        self.window = window
        self.loop: asyncio.AbstractEventLoop | None = None
        self.on_change: BoolHandler | None = None
        self._registered = False
        self._retry_task: asyncio.Task[None] | None = None

    async def _try_register(self) -> tuple[bool, int]:
        def register() -> tuple[int, int]:
            a = win32.api()
            ok = a.wtsapi32.WTSRegisterSessionNotification(self.window.hwnd,
                                                           win32.NOTIFY_FOR_THIS_SESSION)
            return ok, (0 if ok else a.get_last_error())

        ok, err = await asyncio.wrap_future(self.window.call(register))
        if ok:
            self._registered = True
            return True, 0
        return False, err

    async def start(self, on_change: BoolHandler) -> None:
        self.loop = asyncio.get_running_loop()
        self.on_change = on_change
        self.window.ensure_started()
        self.window.add_handler(win32.WM_WTSSESSION_CHANGE, self._on_session)
        ok, err = await self._try_register()
        if ok:
            return
        remaining = max(0, self.REGISTER_ATTEMPTS - 1)
        if remaining == 0:
            self.window.remove_handler(win32.WM_WTSSESSION_CHANGE, self._on_session)
            logger.warning("WTSRegisterSessionNotification failed (%s); lock/unlock won't be seen", err)
            return
        self._retry_task = asyncio.create_task(self._retry_register(remaining, err))

    async def _retry_register(self, attempts: int, last_err: int) -> None:
        err: Any = last_err
        try:
            for _ in range(attempts):  # early at logon (Run key) the WTS service may not answer yet
                await asyncio.sleep(self.REGISTER_RETRY_S)
                if not self.window.running:
                    break
                ok, err = await self._try_register()
                if ok:
                    return
        except asyncio.CancelledError:
            return
        except Exception as e:  # noqa: BLE001
            err = e
        self.window.remove_handler(win32.WM_WTSSESSION_CHANGE, self._on_session)
        logger.warning("WTSRegisterSessionNotification failed (%s); lock/unlock won't be seen", err)

    async def stop(self) -> None:
        task, self._retry_task = self._retry_task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.window.remove_handler(win32.WM_WTSSESSION_CHANGE, self._on_session)
        if self._registered and self.window.running:
            self._registered = False
            try:
                await asyncio.wrap_future(self.window.call(
                    lambda: win32.api().wtsapi32.WTSUnRegisterSessionNotification(self.window.hwnd)))
            except Exception:  # noqa: BLE001
                pass

    def _on_session(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int | None:
        cb = self.on_change
        if cb is not None and wparam in (win32.WTS_SESSION_LOCK, win32.WTS_SESSION_UNLOCK):
            locked = wparam == win32.WTS_SESSION_LOCK
            _schedule(self.loop, lambda: cb(locked))
        return 0


class Win32DisplayState(DisplayStateEvents):
    """``RegisterPowerSettingNotification(hwnd, GUID_CONSOLE_DISPLAY_STATE)``; ``PBT_POWERSETTINGCHANGE`` with
    0 = off, 1 = on, 2 = dimmed. The current state arrives right after registering: it is recorded, not
    delivered, so only transitions reach ``on_change``."""

    supported = True
    STATES: dict[int, DisplayState] = {0: "off", 1: "on", 2: "dimmed"}

    def __init__(self, window: MessageWindow):
        self.window = window
        self.loop: asyncio.AbstractEventLoop | None = None
        self.on_change: Callable[[DisplayState], Awaitable[None]] | None = None
        self._handle: int | None = None
        self._guid: Any = None
        self.last: DisplayState | None = None

    async def start(self, on_change: Callable[[DisplayState], Awaitable[None]]) -> None:
        self.loop = asyncio.get_running_loop()
        self.on_change = on_change
        self.window.ensure_started()
        self.window.add_handler(win32.WM_POWERBROADCAST, self._on_power)
        self._guid = win32.GUID.from_string(win32.GUID_CONSOLE_DISPLAY_STATE)

        def register() -> tuple[Any, int]:
            a = win32.api()
            h = a.user32.RegisterPowerSettingNotification(
                self.window.hwnd, ctypes.byref(self._guid), win32.DEVICE_NOTIFY_WINDOW_HANDLE)
            return h, (0 if h else a.get_last_error())

        handle, err = await asyncio.wrap_future(self.window.call(register))
        self._handle = handle or None
        if not self._handle:
            logger.warning("RegisterPowerSettingNotification failed (%s)", err)

    async def stop(self) -> None:
        self.window.remove_handler(win32.WM_POWERBROADCAST, self._on_power)
        h, self._handle = self._handle, None
        if h and self.window.running:
            try:
                await asyncio.wrap_future(self.window.call(
                    lambda: win32.api().user32.UnregisterPowerSettingNotification(h)))
            except Exception:  # noqa: BLE001
                pass

    def _on_power(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int | None:
        if wparam != win32.PBT_POWERSETTINGCHANGE or not lparam:
            return None
        guid, value = win32.power_setting_dword(lparam)
        if guid.lower() != win32.GUID_CONSOLE_DISPLAY_STATE or value is None:
            return None
        self.deliver(value)
        return 1

    def deliver(self, value: int) -> None:
        state = self.STATES.get(int(value))
        cb = self.on_change
        if state is None or cb is None or state == self.last:
            return
        first = self.last is None
        self.last = state
        if not first:
            _schedule(self.loop, lambda: cb(state))


# --------------------------------------------------------------------------- idle / keep-awake


def idle_ms() -> int:
    """Milliseconds since the last keyboard/mouse input in this session (32-bit tick wrap handled)."""
    a = win32.api()
    lii = win32.LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(win32.LASTINPUTINFO)
    if not a.user32.GetLastInputInfo(ctypes.byref(lii)):
        raise OSError("GetLastInputInfo failed")  # e.g. the secure desktop: keep the last state
    diff = (int(a.kernel32.GetTickCount()) - int(lii.dwTime)) & 0xFFFFFFFF
    return 0 if diff >= 0x80000000 else diff  # input stamped a tick "ahead" of GetTickCount: not 49 days idle


class Win32IdleMonitor(IdleMonitor):
    """Polls ``GetLastInputInfo`` against ``GetTickCount`` every ``poll_interval_s``. Unlike the Wayland notifier
    this is not inhibitor-aware (a playing video doesn't count as input)."""

    supported = True

    def __init__(self, timeout_ms: int, on_idle: NoArgHandler, on_resume: NoArgHandler, poll_interval_s: float = 1.0,
                 idle_ms_fn: Callable[[], int] = idle_ms):
        self.timeout_ms = max(1000, int(timeout_ms))
        self.on_idle = on_idle
        self.on_resume = on_resume
        self.poll_interval_s = max(0.05, float(poll_interval_s))
        self._idle_ms = idle_ms_fn
        self._stop = asyncio.Event()
        self.idle = False

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                ms: int | None = self._idle_ms()
            except Exception as e:  # noqa: BLE001
                logger.debug("GetLastInputInfo failed: %s", e)
                ms = None
            if ms is None:
                pass
            elif not self.idle and ms >= self.timeout_ms:
                self.idle = True
                await self.on_idle()
            elif self.idle and ms < self.timeout_ms:
                self.idle = False
                await self.on_resume()
            try:
                await asyncio.wait_for(self._stop.wait(), self.poll_interval_s)
            except TimeoutError:
                pass

    def stop(self) -> None:
        self._stop.set()


class Win32KeepAwake(KeepAwake):
    """``SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)`` to inhibit and
    ``SetThreadExecutionState(ES_CONTINUOUS)`` to release, on the window thread (the state is per-thread).

    ``[corner] inhibit_sleep`` keeps ``ES_SYSTEM_REQUIRED`` (no sleep), ``inhibit_screensaver`` keeps
    ``ES_DISPLAY_REQUIRED`` (no display off / screen saver); both off = nothing is held. Read at each inhibit, so
    the HUD's "Keep awake while parked" switch applies from the next park on."""

    supported = True
    FLAGS = win32.ES_CONTINUOUS | win32.ES_SYSTEM_REQUIRED | win32.ES_DISPLAY_REQUIRED

    def __init__(self, window: MessageWindow, corner_cfg: Any = None):
        self.window = window
        self.cfg = corner_cfg
        self.active = False

    def flags(self) -> int:
        if self.cfg is None:
            return self.FLAGS
        f = 0
        if getattr(self.cfg, "inhibit_sleep", True):
            f |= win32.ES_SYSTEM_REQUIRED
        if getattr(self.cfg, "inhibit_screensaver", True):
            f |= win32.ES_DISPLAY_REQUIRED
        return win32.ES_CONTINUOUS | f if f else 0

    async def _set(self, flags: int) -> bool:
        self.window.ensure_started()
        prev = await asyncio.wrap_future(self.window.call(
            lambda: win32.api().kernel32.SetThreadExecutionState(flags)))
        return bool(prev)

    async def inhibit(self, app_name: str = "Lumitron-Corner", reason: str = "Mouse pointer parked in corner") -> None:
        if self.active:
            return
        flags = self.flags()
        if not flags:
            return  # keep-awake switched off
        if await self._set(flags):
            self.active = True
            logger.info("Keeping the PC awake (%s)", reason)
        else:
            logger.warning("SetThreadExecutionState failed")

    async def uninhibit(self) -> None:
        if not self.active:
            return
        self.active = False
        if self.window.running:
            await self._set(win32.ES_CONTINUOUS)

    async def close(self) -> None:
        await self.uninhibit()


# --------------------------------------------------------------------------- notifications


def register_aumid_hkey(winreg_mod: Any = None) -> None:
    """Register ``HKCU\\Software\\Classes\\AppUserModelId\\Lumitron.App`` so toasts show "Lumitron"."""
    try:
        wr = winreg_mod
        if wr is None:
            import winreg

            wr = winreg
        key = rf"Software\Classes\AppUserModelId\{AUMID}"
        with wr.CreateKeyEx(wr.HKEY_CURRENT_USER, key, 0, wr.KEY_SET_VALUE) as k:
            wr.SetValueEx(k, "DisplayName", 0, wr.REG_SZ, "Lumitron")  # IconUri would need an .ico
    except (ImportError, OSError) as e:
        logger.debug("AppUserModelId registration failed: %s", e)


class Win32Notifier(Notifier):
    """Toasts via ``windows-toasts`` (WinRT ``ToastNotificationManager``) with one button per action; the click
    arrives on a WinRT thread and runs ``on_action(action_id)`` on the daemon loop. Clicks only reach us while this
    process runs (no COM activator), which is all "Update now" needs; a toast that already moved to the
    notification centre may not deliver its click (the Manager's update banner covers that). Without a toast
    channel: the tray's balloon (``set_fallback``), else False."""

    KEEP_TOASTS = 16

    def __init__(self, toaster_factory: Callable[[], Any] | None = None):
        self._factory = toaster_factory
        self._toaster: Any = None
        self._toast_failed = False
        self._fallback: Callable[..., bool] | None = None
        self._lock = threading.Lock()
        self._live: list[Any] = []  # shown toasts: their WinRT event handlers must outlive the call

    def set_fallback(self, fn: Callable[..., bool] | None) -> None:
        self._fallback = fn

    def _get_toaster(self) -> Any:
        with self._lock:
            if self._toaster is None and not self._toast_failed:
                try:
                    if self._factory is not None:
                        self._toaster = self._factory()
                    else:
                        from windows_toasts import InteractableWindowsToaster

                        register_aumid_hkey()
                        self._toaster = InteractableWindowsToaster("Lumitron", notifierAUMID=AUMID)
                except Exception as e:  # noqa: BLE001 - not installed, or WinRT unavailable
                    logger.info("Toast notifications unavailable: %s", e)
                    self._toast_failed = True
            return self._toaster

    @staticmethod
    def _build_toast(title: str, body: str, actions: Sequence[tuple[str, str]], on_activated: Callable[[Any], None]):
        from windows_toasts import Toast, ToastButton

        toast = Toast(text_fields=[title, body])
        for action_id, label in actions:
            toast.AddAction(ToastButton(label, arguments=action_id))
        toast.on_activated = on_activated
        return toast

    async def notify(
        self,
        title: str,
        body: str,
        actions: Sequence[tuple[str, str]] | None = None,
        on_action: ActionCallback | None = None,
    ) -> bool:
        loop = asyncio.get_running_loop()
        acts = list(actions or ())
        known = {a for a, _ in acts}

        def activated(event: Any) -> None:  # WinRT thread
            action_id = getattr(event, "arguments", None) or ""
            if on_action is None or action_id not in known:
                return  # a click on the toast body (no arguments): nothing to run

            async def _run() -> None:
                res = on_action(action_id)
                if inspect.isawaitable(res):
                    await res

            _schedule(loop, _run)

        toaster = self._get_toaster()
        if toaster is not None:
            try:
                build = getattr(toaster, "build_toast", None) or self._build_toast
                toast = build(title, body, acts, activated)
                toaster.show_toast(toast)
                self._live = [*self._live[-(self.KEEP_TOASTS - 1):], toast]
                return True
            except Exception as e:  # noqa: BLE001
                logger.info("Toast failed (%s); trying the tray", e)
        fb = self._fallback
        if fb is not None:
            try:
                return bool(fb(title, body, acts, on_action))
            except Exception as e:  # noqa: BLE001
                logger.debug("Tray notification failed: %s", e)
        return False

    def stop(self) -> None:
        self._fallback = None


# --------------------------------------------------------------------------- autostart


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "Lumitron"


def app_command() -> list[str]:
    """argv that starts the PC app at login: the frozen ``Lumitron.exe`` (tray + daemon), else the daemon from
    this Python (pythonw.exe: no console window)."""
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return [str(exe)]
    if exe.name.lower() == "python.exe" and exe.with_name("pythonw.exe").is_file():
        exe = exe.with_name("pythonw.exe")
    return [str(exe), "-m", "lumitron_host.cli", "daemon"]


def app_running() -> bool:
    """The frozen app holds ``LumitronAppMutex`` while it runs (OpenMutexW: never creates it)."""
    if not getattr(sys, "frozen", False):
        return False  # a source install has no mutex; `lumitron install` just starts another daemon if asked
    from ...host_update import APP_MUTEX

    a = win32.api()
    h = a.kernel32.OpenMutexW(win32.SYNCHRONIZE, False, APP_MUTEX)
    if not h:
        return False
    a.kernel32.CloseHandle(h)
    return True


class RegistryRunAutostart(Autostart):
    """``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run`` value ``Lumitron`` = the app command (per-user,
    no UAC; roadmap section 0 overrides the Task Scheduler idea). ``start_now`` launches it detached."""

    supported = True

    def __init__(self, winreg_mod: Any = None, command: list[str] | None = None,
                 popen: Callable[..., Any] = subprocess.Popen, is_running: Callable[[], bool] | None = None):
        self._winreg = winreg_mod
        self._command = command
        self._popen = popen
        self._is_running = is_running if is_running is not None else app_running

    @property
    def winreg(self) -> Any:
        if self._winreg is None:
            import winreg

            self._winreg = winreg
        return self._winreg

    @property
    def command(self) -> list[str]:
        return self._command if self._command is not None else app_command()

    def command_line(self) -> str:
        cmd = list(self.command)
        if not cmd:
            return ""
        exe = subprocess.list2cmdline([cmd[0]])
        if not (exe.startswith('"') and exe.endswith('"')):
            exe = f'"{exe}"'
        rest = subprocess.list2cmdline(cmd[1:]) if len(cmd) > 1 else ""
        return f"{exe} {rest}" if rest else exe

    @staticmethod
    def _norm_cmdline(value: str) -> str:
        s = value.strip()
        if s.startswith('"'):
            end = s.find('"', 1)
            if end != -1:
                exe, rest = s[1:end], s[end + 1:].strip()
                s = f"{exe} {rest}" if rest else exe
        return os.path.normcase(s)

    def _read(self) -> str | None:
        wr = self.winreg
        try:
            with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY, 0, wr.KEY_READ) as k:
                val, _typ = wr.QueryValueEx(k, RUN_VALUE)
                return str(val)
        except FileNotFoundError:
            return None
        except OSError:
            return None

    def enable(self, start_now: bool = True) -> str:
        wr = self.winreg
        cmdline = self.command_line()
        with wr.CreateKeyEx(wr.HKEY_CURRENT_USER, RUN_KEY, 0, wr.KEY_SET_VALUE) as k:
            wr.SetValueEx(k, RUN_VALUE, 0, wr.REG_SZ, cmdline)
        msg = f"Lumitron starts at login (HKCU\\{RUN_KEY}\\{RUN_VALUE})"
        if start_now:
            if self._is_running():
                msg += "; already running"
            else:
                flags = win32.CREATE_NEW_PROCESS_GROUP | win32.CREATE_NO_WINDOW
                self._popen(self.command, creationflags=flags, close_fds=True, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                msg += "; started it now"
        return msg

    def disable(self) -> None:
        wr = self.winreg
        try:
            with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY, 0, wr.KEY_SET_VALUE) as k:
                wr.DeleteValue(k, RUN_VALUE)
        except FileNotFoundError:
            pass

    def is_enabled(self) -> bool:
        cur = self._read()
        return cur is not None and self._norm_cmdline(cur) == self._norm_cmdline(self.command_line())


# --------------------------------------------------------------------------- LAN, windows, pointer


class Win32Lan(LanDiscovery):
    """``GetIpNetTable`` (IPv4 neighbour cache, dynamic + static rows) instead of parsing ``arp -a``."""

    def __init__(self, table_fn: Callable[[], bytes] | None = None):
        self._table_fn = table_fn

    @staticmethod
    def _table() -> bytes:
        a = win32.api()
        size = a.ULONG(0)
        rc = a.iphlpapi.GetIpNetTable(None, ctypes.byref(size), False)
        if rc not in (win32.ERROR_INSUFFICIENT_BUFFER, win32.NO_ERROR) or size.value == 0:
            return b""
        for _ in range(3):  # the table can grow between the two calls
            buf = ctypes.create_string_buffer(size.value)
            rc = a.iphlpapi.GetIpNetTable(buf, ctypes.byref(size), False)
            if rc == win32.NO_ERROR:
                return buf.raw[: size.value]
            if rc != win32.ERROR_INSUFFICIENT_BUFFER:
                break
        return b""

    def neighbour_ips(self) -> list[str]:
        try:
            raw = (self._table_fn or self._table)()
        except Exception as e:  # noqa: BLE001
            logger.debug("GetIpNetTable failed: %s", e)
            return []
        out: list[str] = []
        for ip, typ in win32.parse_ipnet_table(raw):
            if typ not in (win32.MIB_IPNET_TYPE_DYNAMIC, win32.MIB_IPNET_TYPE_STATIC):
                continue
            addr = ipaddress.IPv4Address(ip)
            if (addr.is_multicast or addr.is_loopback or addr.is_link_local or addr.is_unspecified
                    or ip == "255.255.255.255" or ip.endswith(".255")):
                continue
            if ip not in out:
                out.append(ip)
        return out


def find_window(caption: str, pid: int | None = None) -> int | None:
    """A visible top-level window titled exactly ``caption`` (owned by ``pid`` if given). Not ``FindWindowW``:
    that also matches hidden helper windows and, say, an Explorer window on a folder of the same name."""
    a = win32.api()
    u = a.user32
    found: list[int] = []

    def visit(hwnd: int, _lparam: int) -> int:
        if not u.IsWindowVisible(hwnd):
            return 1
        n = u.GetWindowTextLengthW(hwnd)
        if n != len(caption):
            return 1
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, buf, n + 1)
        if buf.value != caption:
            return 1
        if pid is not None:
            owner = a.DWORD(0)
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value != pid:
                return 1
        found.append(hwnd)
        return 0  # stop

    u.EnumWindows(a.WNDENUMPROC(visit), 0)
    return found[0] if found else None


def activate_window(caption: str, pid: int | None = None) -> bool:
    """Restore if minimised, then ``SetForegroundWindow``. Windows only lets a process that may set the foreground
    do this: the tray click and a second app start call ``allow_foreground()`` first."""
    u = win32.api().user32
    hwnd = find_window(caption, pid)
    if not hwnd:
        return False
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, win32.SW_RESTORE)
    return bool(u.SetForegroundWindow(hwnd))


def allow_foreground() -> None:
    """``AllowSetForegroundWindow(ASFW_ANY)`` from the process the user just interacted with."""
    try:
        win32.api().user32.AllowSetForegroundWindow(win32.ASFW_ANY)
    except OSError:
        pass


def _pointer_sample() -> tuple[int, int, bool]:
    a = win32.api()
    pt = win32.POINT()
    if not a.user32.GetCursorPos(ctypes.byref(pt)):  # secure desktop (locked, UAC): not a movement
        raise OSError("GetCursorPos failed")
    pressed = any(a.user32.GetAsyncKeyState(vk) & 0x8000
                  for vk in (win32.VK_LBUTTON, win32.VK_RBUTTON, win32.VK_MBUTTON))
    return int(pt.x), int(pt.y), bool(pressed)


async def wait_for_pointer_activity(min_travel: int = 12, interval_s: float = 0.05,
                                    sample: Callable[[], tuple[int, int, bool]] = _pointer_sample) -> bool:
    """Poll ``GetCursorPos`` / ``GetAsyncKeyState`` until the pointer travels ``min_travel`` px or a button goes
    down. Raw Input would also see movement while the cursor is pinned at a screen edge; polling is enough to wake."""
    origin: tuple[int, int] | None = None
    while True:
        try:
            x, y, pressed = sample()
        except Exception:  # noqa: BLE001 - e.g. the secure desktop while locked: keep waiting
            origin = None
        else:
            if origin is None:
                origin = (x, y)  # baseline (again after a stretch on the secure desktop)
            elif pressed or abs(x - origin[0]) + abs(y - origin[1]) >= min_travel:
                return True
        await asyncio.sleep(interval_s)


def set_dpi_aware() -> bool:
    """Per-monitor DPI awareness v2 for this process (capture coordinates are then physical pixels). Must run
    before any window exists; a no-op error once Qt (already PMv2) or an earlier call set it."""
    a = win32.api()
    fn = getattr(a.user32, "SetProcessDpiAwarenessContext", None)
    if fn is not None:
        try:
            if fn(ctypes.c_void_p(win32.DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)):
                return True
            if a.get_last_error() == 5:  # ERROR_ACCESS_DENIED: already set (Qt, the manifest, an earlier call)
                return True
        except OSError:
            pass
    if a.shcore is not None:
        try:
            return a.shcore.SetProcessDpiAwareness(win32.PROCESS_PER_MONITOR_DPI_AWARE) == 0
        except OSError:
            pass
    return False

