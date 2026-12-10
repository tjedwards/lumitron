"""PySide6 QML host: ``python -m lumitron_host.ui.pyside_host <window> [qml args...] [--check-ms N]``.

``window`` is ``manager``, ``corner`` or ``overlay`` (see :data:`lumitron_host.ui.WINDOWS`); the rest
goes to the QML as ``Qt.application.arguments`` (``--api URL``, ``--tab NAME``, ``--port N``).
``--check-ms N`` loads the window, runs the event loop for N ms and exits 1 if QML reported any
warning or error (headless smoke test: ``QT_QPA_PLATFORM=offscreen``).

Needs the ``ui`` extra (``uv sync --extra ui``).
"""

from __future__ import annotations

import signal
import sys
from typing import Any, Sequence

from . import WINDOWS, window_path

WDA_EXCLUDEFROMCAPTURE = 0x11


def _split_args(argv: Sequence[str]) -> tuple[str, list[str], int | None]:
    """(window, qml args, check ms) from the command line after the program name."""
    if not argv or argv[0] not in WINDOWS:
        raise SystemExit(f"usage: python -m lumitron_host.ui.pyside_host {{{'|'.join(WINDOWS)}}} "
                         "[qml args...] [--check-ms N]")
    window, rest, check_ms = argv[0], list(argv[1:]), None
    if rest[:1] == ["--"]:
        rest = rest[1:]
    if "--check-ms" in rest:
        i = rest.index("--check-ms")
        try:
            check_ms = int(rest[i + 1])
        except (IndexError, ValueError):
            raise SystemExit("--check-ms needs a number of milliseconds") from None
        del rest[i:i + 2]
    return window, rest, check_ms


def _exclude_from_capture(win: Any, platform_name: str) -> None:
    """Keep the selector out of screen captures. Windows only, and only from the owning process."""
    if sys.platform != "win32" or platform_name != "windows":
        return  # KDE: screen.py's KWin script does it for the qml6 layer-shell surface; offscreen: nothing to hide
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetWindowDisplayAffinity.argtypes = (wintypes.HWND, wintypes.DWORD)
    user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    hwnd = int(win.winId())
    if hwnd and not user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        print(f"SetWindowDisplayAffinity failed (error {ctypes.get_last_error()})", file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    window, qml_args, check_ms = _split_args(argv[1:])
    try:
        from PySide6.QtCore import QTimer, QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlApplicationEngine
        from PySide6.QtQuickControls2 import QQuickStyle
    except ImportError as e:
        print(f"PySide6 is not installed ({e}); install the ui extra: uv sync --extra ui", file=sys.stderr)
        return 2

    signal.signal(signal.SIGINT, signal.SIG_DFL)
    # argv[0] stays first so Qt never takes a QML argument for the program name.
    app = QGuiApplication([argv[0], *qml_args])
    app.setApplicationName("Lumitron")
    # Always Basic: native styles (Windows) refuse the customised controls, and a session's
    # QT_QUICK_CONTROLS_STYLE (Plasma exports org.kde.desktop) is not bundled with PySide6.
    QQuickStyle.setStyle("Basic")

    engine = QQmlApplicationEngine()
    warnings: list[str] = []
    engine.warnings.connect(lambda ws: warnings.extend(w.toString() for w in ws))
    engine.quit.connect(app.quit)
    engine.exit.connect(app.exit)
    engine.load(QUrl.fromLocalFile(str(window_path(window, "pyside"))))
    roots = engine.rootObjects()
    if not roots:
        for w in warnings:
            print(w, file=sys.stderr)
        print(f"Could not load the {window} window", file=sys.stderr)
        del engine
        return 1
    root = roots[0]
    # Tool windows may not count for quit-on-last-window-closed: quit once the root stays hidden
    # (re-checked after a beat, so a native window re-created by a flags change does not quit).
    def _hidden_check() -> None:
        if not root.isVisible():
            app.quit()

    root.visibleChanged.connect(lambda visible: None if visible else QTimer.singleShot(200, _hidden_check))
    if window == "overlay":
        _exclude_from_capture(root, app.platformName())
    if check_ms is not None:
        QTimer.singleShot(max(0, check_ms), app.quit)

    rc = app.exec()
    del root, roots
    del engine  # before the application object goes away (PySide6 shutdown crash)
    if check_ms is not None:
        for w in warnings:
            print(f"QML: {w}", file=sys.stderr)
        return 1 if warnings else rc
    return rc


if __name__ == "__main__":
    sys.exit(main())
