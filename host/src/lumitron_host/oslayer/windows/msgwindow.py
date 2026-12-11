"""The hidden top-level window every Windows adapter shares, and the thread that pumps its messages.

Not ``HWND_MESSAGE``: message-only windows get neither broadcasts (``WM_POWERBROADCAST``) nor
``WM_QUERYENDSESSION`` / ``WM_ENDSESSION``, and ``ShutdownBlockReasonCreate`` needs a top-level window. The window
is ``WS_OVERLAPPED``, zero-sized and never shown.

Handlers run on the window thread. Some APIs are tied to the calling thread (``SetThreadExecutionState``) or to the
thread that owns the window (``ShutdownBlockReasonCreate``, the notification registrations): ``call()`` runs a
function there and returns a ``concurrent.futures.Future``.
"""

from __future__ import annotations

import collections
import concurrent.futures
import ctypes
import logging
import os
import threading
from collections.abc import Callable
from typing import Any

from . import win32

logger = logging.getLogger("lumitron_host.oslayer.windows")

Handler = Callable[[int, int, int, int], "int | None"]


class MessageWindow:
    def __init__(self, title: str = "Lumitron (hidden)") -> None:
        self.title = title
        self.hwnd: int | None = None
        self._handlers: dict[int, list[Handler]] = collections.defaultdict(list)
        self._hlock = threading.Lock()
        self._qlock = threading.Lock()
        self._queue: collections.deque[tuple[Callable[[], Any], concurrent.futures.Future]] = collections.deque()
        self._closing = False
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._start_lock = threading.Lock()
        self._wndproc_ref: Any = None  # the ctypes callback must outlive the window

    # ------------------------------------------------------------------ lifecycle
    @property
    def running(self) -> bool:
        return not self._closing and self._thread is not None and self._thread.is_alive() and self.hwnd is not None

    def ensure_started(self, timeout: float = 5.0) -> None:
        """Start the window thread once; raise OSError if the window could not be created."""
        with self._start_lock:
            if self.running:
                return
            with self._qlock:
                self._closing = False
            self._ready.clear()
            self._error = None
            self._thread = threading.Thread(target=self._run, name="lumitron-win32-window", daemon=True)
            self._thread.start()
            if not self._ready.wait(timeout):
                raise OSError("the hidden Win32 window did not start")
            if self._error is not None:
                raise OSError(f"the hidden Win32 window failed: {self._error}")

    def stop(self, timeout: float = 5.0) -> None:
        with self._qlock:
            self._closing = True
            thread, hwnd = self._thread, self.hwnd
        if thread is None:
            return
        if hwnd and thread.is_alive():
            win32.api().user32.PostMessageW(hwnd, win32.WM_CLOSE, 0, 0)
        if thread is not threading.current_thread():
            thread.join(timeout)
        leftover: list[concurrent.futures.Future] = []
        with self._qlock:
            self._thread = None
            self.hwnd = None
            while self._queue:
                _, fut = self._queue.popleft()
                leftover.append(fut)
        for fut in leftover:
            if not fut.done():
                fut.set_exception(OSError("the hidden Win32 window is closed"))

    def on_window_thread(self) -> bool:
        return self._thread is not None and threading.current_thread() is self._thread

    # ------------------------------------------------------------------ handlers
    def add_handler(self, msg: int, fn: Handler) -> None:
        with self._hlock:
            self._handlers[msg].append(fn)

    def remove_handler(self, msg: int, fn: Handler) -> None:
        with self._hlock:
            try:
                self._handlers[msg].remove(fn)
            except ValueError:
                pass

    def dispatch(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int | None:
        """Run every handler for ``msg``; the first non-None result is the window procedure's result."""
        with self._hlock:
            handlers = list(self._handlers.get(msg, ()))
        result: int | None = None
        for fn in handlers:
            try:
                r = fn(hwnd, msg, wparam, lparam)
            except Exception:  # noqa: BLE001 - never let an exception unwind into the WNDPROC
                logger.exception("Win32 message handler for 0x%04x failed", msg)
                continue
            if result is None and r is not None:
                result = int(r)
        return result

    # ------------------------------------------------------------------ cross-thread calls
    def call(self, fn: Callable[[], Any]) -> concurrent.futures.Future:
        """Run ``fn`` on the window thread (now, if this is that thread)."""
        fut: concurrent.futures.Future = concurrent.futures.Future()
        if self.on_window_thread():
            self._run_call(fn, fut)
            return fut
        with self._qlock:
            if self._closing:
                fut.set_exception(OSError("the hidden Win32 window is closed"))
                return fut
        if not self.running:
            try:
                self.ensure_started()
            except OSError as e:
                fut.set_exception(e)
                return fut
        with self._qlock:
            hwnd = self.hwnd
            if self._closing or not hwnd:
                fut.set_exception(OSError("the hidden Win32 window is closed"))
                return fut
            self._queue.append((fn, fut))
        if not win32.api().user32.PostMessageW(hwnd, win32.WM_APP, 0, 0):
            with self._qlock:
                try:
                    self._queue.remove((fn, fut))
                    removed = True
                except ValueError:
                    removed = False
            if removed:
                fut.set_exception(OSError(f"PostMessageW failed ({win32.api().get_last_error()})"))
        return fut

    def call_sync(self, fn: Callable[[], Any], timeout: float = 5.0) -> Any:
        return self.call(fn).result(timeout)

    @staticmethod
    def _run_call(fn: Callable[[], Any], fut: concurrent.futures.Future) -> None:
        if not fut.set_running_or_notify_cancel():
            return
        try:
            fut.set_result(fn())
        except BaseException as e:  # noqa: BLE001 - delivered to the caller
            fut.set_exception(e)

    def drain_calls(self) -> None:
        """Run queued ``call()`` requests now (window thread only: a handler that blocks uses it)."""
        if self._thread is not None and not self.on_window_thread():
            return
        self._drain_queue()

    def _drain_queue(self) -> None:
        while True:
            with self._qlock:
                if not self._queue:
                    break
                fn, fut = self._queue.popleft()
            self._run_call(fn, fut)

    # ------------------------------------------------------------------ the thread
    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        a = win32.api()
        try:
            if msg == win32.WM_APP:
                self._drain_queue()
                return 0
            if msg == win32.WM_CLOSE:
                self._drain_queue()
                a.user32.DestroyWindow(hwnd)
                return 0
            if msg == win32.WM_DESTROY:
                a.user32.PostQuitMessage(0)
                return 0
            res = self.dispatch(hwnd, msg, wparam, lparam)
            if res is not None:
                return res
        except Exception:  # noqa: BLE001
            logger.exception("Win32 window procedure failed")
        return a.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _run(self) -> None:  # pragma: no cover - needs a real Win32 message loop (Windows CI covers it)
        a = win32.api()
        class_name = f"Lumitron.Hidden.{os.getpid()}.{id(self):x}"
        hinst = a.kernel32.GetModuleHandleW(None)
        atom = 0
        try:
            self._wndproc_ref = a.WNDPROC(self._wndproc)
            wc = a.WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(a.WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = class_name
            atom = a.user32.RegisterClassExW(ctypes.byref(wc))
            if not atom:
                raise OSError(f"RegisterClassExW failed ({a.get_last_error()})")
            hwnd = a.user32.CreateWindowExW(0, class_name, self.title, win32.WS_OVERLAPPED, 0, 0, 0, 0,
                                            None, None, hinst, None)
            if not hwnd:
                raise OSError(f"CreateWindowExW failed ({a.get_last_error()})")
            self.hwnd = hwnd
        except BaseException as e:  # noqa: BLE001
            self._error = e
            self._ready.set()
            if atom:
                a.user32.UnregisterClassW(class_name, hinst)
            return
        self._ready.set()
        msg = a.MSG()
        try:
            while a.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                a.user32.TranslateMessage(ctypes.byref(msg))
                a.user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            with self._qlock:
                self._closing = True
            self._drain_queue()  # anything queued before closing runs here, still on this thread (with hwnd intact)
            with self._qlock:
                self.hwnd = None
            a.user32.UnregisterClassW(class_name, hinst)
