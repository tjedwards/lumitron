"""The Windows desktop app: a tray icon (PySide6) with the daemon running in-process on a background thread.

Started by the frozen entry ``packaging/windows/lumitron_app.py`` after it took the single-instance mutex and ran
any scheduled update. The app lives exactly as long as the daemon: whenever the daemon stops (tray "Quit",
``HostUpdateSource.on_restart`` before the installer runs, ``WM_ENDSESSION``, a crash) the Qt loop quits, the entry
returns and the process exits, which releases the mutex the installer waits on.

``DaemonThread`` is Qt-free (tested on every OS); Qt is imported only inside ``run()``.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .tray_menu import TrayMenu, app_icon, create_tray, qt_classes

logger = logging.getLogger("lumitron_host.desktop_app")

STOP_GRACE_S = 10.0  # a stop request that hasn't finished the daemon by then quits the app anyway
POLL_MS = 250


class DaemonThread:
    """Runs ``daemon.run()`` in its own asyncio loop on a background thread.

    ``factory`` builds the daemon *inside* the thread (``LGC6Daemon.__init__`` creates asyncio objects).
    ``finished`` is set when ``run()`` returns or raises; ``error`` keeps the exception.
    """

    def __init__(self, factory: Callable[[], Any], name: str = "lumitron-daemon"):
        self._factory = factory
        self.daemon: Any = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.error: BaseException | None = None
        self.started = threading.Event()
        self.finished = threading.Event()
        self.stop_requested_at: float | None = None
        self._thread = threading.Thread(target=self._main, name=name, daemon=True)

    def start(self, timeout: float = 30.0) -> bool:
        """Start the thread; True once the daemon object exists and its loop runs (False: it failed first)."""
        self._thread.start()
        self.started.wait(timeout)
        return self.started.is_set() and not self.finished.is_set()

    def _main(self) -> None:
        loop = asyncio.new_event_loop()
        self.loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._amain())
        except BaseException as e:  # noqa: BLE001 - reported through .error; the app quits on .finished
            self.error = e
            logger.exception("The Lumitron daemon stopped with an error")
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:  # noqa: BLE001
                pass
            loop.close()
            self.started.set()  # never leave start() waiting
            self.finished.set()

    async def _amain(self) -> None:
        self.daemon = self._factory()
        if self.stop_requested_at is not None:  # Quit clicked before the loop existed
            self.daemon._stop_event.set()
        self.started.set()
        await self.daemon.run()

    def request_stop(self) -> None:
        """Ask the daemon to shut down (thread-safe, idempotent)."""
        if self.stop_requested_at is None:
            self.stop_requested_at = time.monotonic()
            logger.info("Quit requested: stopping the Lumitron daemon")
        loop, daemon = self.loop, self.daemon
        if loop is None or daemon is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(daemon._stop_event.set)
        except RuntimeError:  # loop closed meanwhile
            pass

    def should_quit(self, now: float | None = None) -> bool:
        """True when the app should end: the daemon finished, or a stop request ran past ``STOP_GRACE_S``."""
        if self.finished.is_set():
            return True
        if self.stop_requested_at is None:
            return False
        return (time.monotonic() if now is None else now) - self.stop_requested_at > STOP_GRACE_S

    def remaining_grace(self, now: float | None = None) -> float:
        """Seconds left in ``STOP_GRACE_S`` since ``request_stop()`` (0.0 if expired)."""
        if self.stop_requested_at is None:
            return STOP_GRACE_S
        elapsed = (time.monotonic() if now is None else now) - self.stop_requested_at
        return max(0.0, STOP_GRACE_S - elapsed)

    def submit(self, coro_fn: Callable[[], Any]) -> Any:
        """Run ``coro_fn()`` on the daemon loop; returns the concurrent future (None if the daemon is gone)."""
        loop = self.loop
        if loop is None or self.finished.is_set() or loop.is_closed():
            return None
        coro = coro_fn()
        try:
            return asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            if inspect.iscoroutine(coro):
                coro.close()
            return None

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)


class InProcessTrayActions:
    """``tray_menu.TrayActions`` for the daemon in this process: calls go onto its loop with ``dt.submit``."""

    def __init__(self, dt: DaemonThread, layer: Any):
        self.dt = dt
        self.layer = layer

    def open_manager(self) -> None:
        allow = getattr(self.layer, "allow_foreground", None)
        if allow is not None:
            allow()  # this click gives us the foreground right; pass it on to the Manager process
        self.dt.submit(lambda: self.dt.daemon._open_lumitron_ui())

    def corner(self) -> str | None:
        daemon = self.dt.daemon
        if daemon is None or self.dt.finished.is_set():
            return None
        return daemon.cfg.corner.choice

    def set_corner(self, choice: str) -> None:
        self.dt.submit(lambda: self.dt.daemon.set_corner_choice(choice))

    def quit(self) -> None:
        self.dt.request_stop()

    def restart_app(self) -> None:
        """Start a new copy that waits for this one to exit (RESTART_FLAG), then stop like Quit."""
        try:
            spawn_restart()
        except Exception as e:  # noqa: BLE001 - never quit without a successor
            logger.warning("Restart Lumitron: could not start the new copy: %s", e)
            return
        logger.info("Restart Lumitron requested from the tray")
        daemon = getattr(self.dt, "daemon", None)
        proc = getattr(daemon, "_ui_proc", None)
        if proc is not None and proc.returncode is None:
            daemon.mark_reopen_manager()   # the stop closes the Manager (our child); the new copy reopens it
        self.dt.request_stop()

    def restart_panel(self) -> None:
        self.dt.submit(lambda: self.dt.daemon.restart_panel_usb())

    def hard_restart_panel(self) -> None:
        self.dt.submit(lambda: self.dt.daemon.hard_restart_panel_usb())

    def can_grab(self) -> bool:
        daemon = self.dt.daemon
        if daemon is None or self.dt.finished.is_set():
            return False
        fn = getattr(daemon, "can_grab_screen", None)
        return bool(fn()) if callable(fn) else False

    def grab_image(self) -> None:
        self.dt.submit(lambda: self.dt.daemon.grab_recent_image())

    def paste_image(self) -> None:
        allow = getattr(self.layer, "allow_foreground", None)
        if allow is not None:
            allow()
        self.dt.submit(lambda: self.dt.daemon.open_image({"clipboard": True, "notify": True}))


RESTART_FLAG = "--restart-wait"   # keep in step with packaging/windows/lumitron_app.RESTART_FLAG


def restart_argv() -> list[str]:
    """argv for the new copy: the frozen Lumitron.exe, or (dev) this python running the same entry."""
    if getattr(sys, "frozen", False):
        return [sys.executable, RESTART_FLAG]
    entry = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "lumitron_app.py"
    return [sys.executable, str(entry), RESTART_FLAG]


def spawn_restart(popen: Any = None) -> Any:
    import subprocess

    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # outlives this process
    return (popen or subprocess.Popen)(restart_argv(), creationflags=flags, close_fds=True,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)


def open_manager_if_unpaired(dt: DaemonThread, actions: Any) -> bool:
    """A new install (no pairing saved): open the Manager at start, which opens "Set up panel over USB" itself.
    Otherwise the app would only sit in the tray while the panel refuses it."""
    ctl = getattr(dt.daemon, "lumitron", None)
    try:
        unpaired = ctl is not None and ctl.pc.enabled and ctl.pairing_state() == "none"
    except Exception:  # noqa: BLE001 - never stop the app over this
        return False
    if unpaired:
        logger.info("No panel pairing on this PC yet: opening the Lumitron Manager for USB setup")
        actions.open_manager()
    return unpaired


def setup_logging(log_dir: Path, debug: bool = False) -> None:
    """A rotating log file (the windowed exe has no console)."""
    from logging.handlers import RotatingFileHandler

    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(log_dir / "lumitron.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass
    if sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    if not debug:
        logging.getLogger("websockets").setLevel(logging.WARNING)


def default_daemon_factory() -> Any:
    from .config import AppConfig
    from .daemon import LGC6Daemon

    return LGC6Daemon(AppConfig.load())


def schedule_open_path(dt: DaemonThread, open_path: str, timeout_s: float = 10.0) -> Any:
    """First start with a file argument: wait for HTTP + first panel discovery (up to timeout_s), then open."""

    async def _open() -> None:
        daemon = dt.daemon
        if daemon is None:
            return
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if daemon._stop_event.is_set():
                return
            ctl = getattr(daemon, "lumitron", None)
            if (getattr(daemon, "_http_server", None) is not None
                    and ctl is not None and ctl.host is not None and ctl.pong is not None):
                break
            await asyncio.sleep(0.1)
        if not daemon._stop_event.is_set():
            await daemon.open_image({"path": open_path, "notify": True})

    return dt.submit(_open)


def run(
    argv: list[str] | None = None,
    factory: Callable[[], Any] = default_daemon_factory,
    open_path: str | None = None,
) -> int:
    """Tray + in-process daemon until the daemon stops. Needs PySide6 (the ``ui`` extra)."""
    from . import oslayer

    layer = oslayer.current()
    setup_logging(layer.paths.log_dir, debug="--debug" in (argv or []))
    try:
        from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
        from PySide6.QtWidgets import QApplication, QSystemTrayIcon
    except ImportError as e:
        logger.error("PySide6 is not installed (%s); install the ui extra", e)
        return 2

    prepare = getattr(layer, "prepare_app", None)
    if prepare is not None:
        prepare()  # Windows: AppUserModelID for toasts, before any window exists

    # reuse one left by an earlier caller (tests): a second QApplication raises
    app = QApplication.instance() or QApplication([sys.argv[0] if sys.argv else "lumitron"])
    app.setApplicationName("Lumitron")
    app.setWindowIcon(app_icon(qt_classes()))  # the Manager / HUD windows and toasts
    app.setQuitOnLastWindowClosed(False)

    # The daemon gets the same (cached) notifier: wire the balloon fallback before it can notify anything
    notifier = layer.notifier()
    dt = DaemonThread(factory)
    if not dt.start():
        logger.error("The Lumitron daemon did not start: %s", dt.error)
        return 1

    # Corner HUD in this process: shows at once on park (a new UI process takes ~1 s to appear)
    try:
        from .ui.inproc_hud import create_hud_host

        hud = create_hud_host(app)
    except Exception as e:  # noqa: BLE001
        logger.warning("Corner HUD: in-process host unavailable: %s", e)
        hud = None
    if hud is not None and dt.daemon is not None:
        dt.daemon.popup_host = hud

    actions = InProcessTrayActions(dt, layer)
    model = TrayMenu(actions, autostart=layer.autostart() if layer.caps.autostart else None)
    tray, menu = create_tray(app, model, qt_classes())

    # Balloon fallback for notifications (no toast channel): clicking the message runs the first action.
    # balloon() is called on the daemon thread; the queued slot updates pending_click and shows on the GUI thread.
    supports_messages = QSystemTrayIcon.supportsMessages()
    pending_click: dict[str, Any] = {}
    tray_shown = threading.Event()

    class _Bridge(QObject):
        show_message = Signal(str, str, object)

        @Slot(str, str, object)
        def _show(self, title: str, body: str, click_fn: Any) -> None:
            if not tray_shown.is_set():
                return
            pending_click.clear()
            if click_fn is not None:
                pending_click["fn"] = click_fn
            tray.showMessage(title, body, QSystemTrayIcon.MessageIcon.Information)

    bridge = _Bridge(app)
    bridge.show_message.connect(bridge._show, Qt.ConnectionType.QueuedConnection)

    def balloon(title: str, body: str, actions: Any = None, on_action: Any = None) -> bool:
        if not tray_shown.is_set() or not supports_messages:
            return False
        click_fn = (on_action, list(actions)[0][0]) if (actions and on_action is not None) else None
        bridge.show_message.emit(title, body, click_fn)
        return True

    def on_message_clicked() -> None:
        fn = pending_click.pop("fn", None)
        if fn is None:
            return
        cb, action_id = fn

        async def _run() -> None:
            res = cb(action_id)
            if inspect.isawaitable(res):
                await res

        dt.submit(_run)

    tray.messageClicked.connect(on_message_clicked)
    if hasattr(notifier, "set_fallback"):
        notifier.set_fallback(balloon)
    tray.show()
    tray_shown.set()
    if open_path is not None:
        schedule_open_path(dt, open_path)
    else:
        open_manager_if_unpaired(dt, actions)

    def poll() -> None:
        if dt.should_quit():
            if not dt.finished.is_set():
                logger.warning("The daemon did not stop within %.0f s of Quit: quitting anyway", STOP_GRACE_S)
            timer.stop()
            tray_shown.clear()
            tray.hide()
            app.quit()

    timer = QTimer()
    timer.timeout.connect(poll)
    timer.start(POLL_MS)
    app.aboutToQuit.connect(dt.request_stop)

    try:
        rc = app.exec()
    finally:
        # Qt may leave exec() on its own (session end): never return while the daemon still shuts down
        if hasattr(notifier, "set_fallback"):
            notifier.set_fallback(None)
        tray_shown.clear()
        tray.hide()
        dt.request_stop()
        dt.join(dt.remaining_grace())
        _shutdown_qt(app, dt, timer, menu)
    return 1 if (dt.error is not None and rc == 0) else rc


def _shutdown_qt(app: Any, dt: DaemonThread, *parentless: Any) -> None:
    """Take Qt down before returning. Closures (``poll`` and the timer that calls it) keep the QApplication alive
    past ``run()``, and Qt then tore it down inside ExitProcess, in no set order: an access violation in
    pyside6.abi3.dll on most quits. Order: detach the in-process HUD from the daemon (its thread may still be
    finishing), delete the parentless objects (a QWidget must not outlive the QApplication), then the
    application with its children (tray, HUD, bridge)."""
    import shiboken6

    if dt.daemon is not None:
        dt.daemon.popup_host = None
    for obj in parentless:
        try:
            if shiboken6.isValid(obj):
                shiboken6.delete(obj)
        except Exception as e:  # noqa: BLE001
            logger.debug("Qt shutdown: %s", e)
    try:
        app.shutdown()
    except Exception as e:  # noqa: BLE001
        logger.warning("Qt shutdown failed: %s", e)
