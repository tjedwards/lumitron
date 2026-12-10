"""Windows adapters, stubbed until wave D. Each docstring names the Win32 API the real one will use.

Shared plan for wave D (from the G2b review):
- One Win32 thread, started by ``WindowsLayer.start()`` and stopped by ``close()``, runs a message pump
  for a hidden **top-level** window (``WS_OVERLAPPED``, no parent, never shown). Not ``HWND_MESSAGE``:
  message-only windows get neither broadcasts nor ``WM_QUERYENDSESSION`` / ``WM_ENDSESSION``, and
  ``ShutdownBlockReasonCreate`` needs a top-level window. That one window serves power, session-lock,
  display-state and Raw Input registrations; ``SetThreadExecutionState`` runs on the same thread
  (posted ``WM_APP`` messages), since its state is per-thread.
- The thread hands events to the asyncio loop captured in ``start()`` via ``call_soon_threadsafe`` /
  ``run_coroutine_threadsafe``. Suspend and session-end grace only lasts until the window procedure
  returns, so for those it blocks on ``run_coroutine_threadsafe(...).result(timeout≈1.8 s)``.
"""

from __future__ import annotations

from ..base import DelayKind, DelayLock
from ..null import (
    NullAutostart,
    NullDisplayState,
    NullIdleMonitor,
    NullKeepAwake,
    NullLan,
    NullLockMonitor,
    NullNotifier,
    NullPointerTracker,
    NullPowerEvents,
)


class Win32PowerEvents(NullPowerEvents):
    """Sleep/resume: ``RegisterSuspendResumeNotification`` on the hidden window, then
    ``WM_POWERBROADCAST`` with ``PBT_APMSUSPEND`` (-> on_sleep(True)) and ``PBT_APMRESUMEAUTOMATIC``
    (-> on_sleep(False)). Shutdown/logoff: ``WM_QUERYENDSESSION`` (-> on_shutdown(True)) and
    ``WM_ENDSESSION`` (FALSE -> on_shutdown(False); TRUE -> also run the daemon's stop callback, since
    no SIGTERM follows). ``acquire_delay("shutdown")`` -> ``ShutdownBlockReasonCreate`` /
    ``ShutdownBlockReasonDestroy`` (marshalled to the window thread); ``acquire_delay("sleep")`` -> None
    (Windows has no sleep delay; PBT_APMSUSPEND allows ~2 s inside the window procedure)."""

    async def acquire_delay(self, kind: DelayKind, why: str) -> DelayLock | None:
        return None


class Win32SessionLockMonitor(NullLockMonitor):
    """``WTSRegisterSessionNotification(hwnd, NOTIFY_FOR_THIS_SESSION)``; ``WM_WTSSESSION_CHANGE`` with
    ``WTS_SESSION_LOCK`` / ``WTS_SESSION_UNLOCK``. Unregister with ``WTSUnRegisterSessionNotification``."""


class Win32IdleMonitor(NullIdleMonitor):
    """Polls ``GetLastInputInfo`` against ``GetTickCount`` every ``poll_interval_s``. Unlike the Wayland
    notifier this is not inhibitor-aware (a playing video doesn't count as input)."""


class Win32DisplayState(NullDisplayState):
    """``RegisterPowerSettingNotification(hwnd, GUID_CONSOLE_DISPLAY_STATE)``; ``WM_POWERBROADCAST`` /
    ``PBT_POWERSETTINGCHANGE`` with 0 = off, 1 = on, 2 = dimmed. An initial "on" arrives on
    registration. On Modern Standby (S0ix) machines there is no PBT_APMSUSPEND, so display-off is the
    sleep cue (also sent on plain monitor timeout: the daemon must tell the two apart in wave D)."""


class Win32KeepAwake(NullKeepAwake):
    """``SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)`` to inhibit and
    ``SetThreadExecutionState(ES_CONTINUOUS)`` to release, on the window thread (the state is per-thread)."""


class Win32PointerTracker(NullPointerTracker):
    """``RegisterRawInputDevices`` (usage page 1, usage 2 = mouse, ``RIDEV_INPUTSINK``) on the hidden
    window; ``WM_INPUT`` -> ``GetRawInputData`` relative deltas, buttons and wheel. The registration is
    shared (ref-counted) with ``wait_for_pointer_activity`` so neither ``RIDEV_REMOVE``s the other's.
    Alternative if Raw Input is awkward: pynput."""


class Win32Notifier(NullNotifier):
    """A WinRT toast (``Windows.UI.Notifications.ToastNotificationManager``) or a tray balloon
    (``Shell_NotifyIcon`` with ``NIF_INFO``) once the tray icon exists."""


class RegistryRunAutostart(NullAutostart):
    """``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run`` value ``Lumitron`` = the installed
    ``lumitron.exe daemon`` command (per-user, no UAC; roadmap section 0 overrides the Task Scheduler
    idea in section 8). ``start_now`` launches it detached (``CreateProcess`` with
    ``DETACHED_PROCESS``)."""


class Win32Lan(NullLan):
    """``GetIpNetTable2(AF_INET)`` for the neighbour cache (no ``arp -a`` parsing). Until then ``[]``:
    the portable /24 sweep in ``lumitron_host.discovery`` still finds panels."""
