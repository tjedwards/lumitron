"""The Linux tray icon: ``python -m lumitron_host.ui.tray [--port N] [--check-ms N]``.

The daemon is a headless systemd user service, so the icon lives in a process of its own, which the daemon starts
as the transient user unit ``lumitron-tray`` (``LGC6Daemon._start_tray``): systemd allows one such unit per user,
so there is one icon per session, and the daemon stops it when it stops. Plasma shows ``QSystemTrayIcon`` as a
StatusNotifierItem. The menu is ``tray_menu.TrayMenu`` (the Windows tray's), talking to the daemon over HTTP.

No tray (no StatusNotifierWatcher yet at login, or a desktop without one): it waits up to ``WAIT_TRAY_S``, then
exits quietly. A daemon gone for ``ORPHAN_S`` (crashed, not restarted) ends it too.

``--check-ms N``: build the icon and menu, run N ms and exit (offscreen smoke test, no tray needed).
Imports only the standard library, PySide6 and ``tray_menu``: it may run under the system python3.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from collections.abc import Sequence

from ..tray_menu import HttpTrayActions, TrayMenu, app_icon, create_tray, qt_classes

logger = logging.getLogger("lumitron_host.tray")

WAIT_TRAY_S = 60.0
ORPHAN_S = 60.0
CHECK_EVERY_MS = 5000


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lumitron-tray")
    ap.add_argument("--port", type=int, default=49152)
    ap.add_argument("--check-ms", type=int, default=None)
    args = ap.parse_args(list(sys.argv[1:] if argv is None else argv))
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        from PySide6.QtCore import QMetaObject, Qt, QTimer
        from PySide6.QtWidgets import QApplication
        qt = qt_classes()
    except ImportError as e:
        print(f"PySide6 is not available ({e}); no tray icon", file=sys.stderr)
        return 0  # nothing to fix at run time: the daemon logged how to get one

    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    app = QApplication([sys.argv[0] if sys.argv else "lumitron-tray"])
    app.setApplicationName("Lumitron")
    app.setWindowIcon(app_icon(qt))
    app.setDesktopFileName("lumitron")
    app.setQuitOnLastWindowClosed(False)

    # on_quit runs on the request thread: queue the quit onto the GUI thread
    actions = HttpTrayActions(args.port, on_quit=lambda: QMetaObject.invokeMethod(
        app, "quit", Qt.ConnectionType.QueuedConnection))
    model = TrayMenu(actions)
    tray, menu = create_tray(app, model, qt)

    if args.check_ms is not None:
        menu._lumitron_refresh()
        QTimer.singleShot(max(0, args.check_ms), app.quit)
        rc = app.exec()
        print(f"tray ok: {len(menu.actions())} menu entries, tray available: "
              f"{qt.QSystemTrayIcon.isSystemTrayAvailable()}")
        return rc

    started = time.monotonic()
    last_alive = [time.monotonic()]

    def check() -> None:
        now = time.monotonic()
        if not tray.isVisible():
            if qt.QSystemTrayIcon.isSystemTrayAvailable():
                tray.show()
                logger.info("Tray icon shown")
            elif now - started > WAIT_TRAY_S:
                logger.info("No system tray after %.0f s: exiting", WAIT_TRAY_S)
                app.quit()
                return
        if actions.alive():
            last_alive[0] = now
        elif now - last_alive[0] > ORPHAN_S:
            logger.info("The daemon has been gone for %.0f s: exiting", ORPHAN_S)
            app.quit()

    timer = QTimer()
    timer.timeout.connect(check)
    timer.start(CHECK_EVERY_MS)
    QTimer.singleShot(0, check)
    rc = app.exec()
    timer.stop()
    tray.hide()
    del tray, menu
    return rc


if __name__ == "__main__":
    sys.exit(main())
