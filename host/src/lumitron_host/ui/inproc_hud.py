"""The corner HUD inside the tray app's own Qt process (Windows desktop app).

A fresh ``Lumitron.exe --ui-host corner`` process takes about a second to show a window (process start, Python,
Qt, QML compile), and Windows shows the "working" pointer meanwhile. The tray app already runs Qt on its main
thread, so it compiles ``qml/plain/corner_popup.qml`` once at start-up and creates a new window from it on each
park (fresh state, like a new process) and destroys it on leave.

``show`` / ``hide`` are called from the daemon's thread: they only emit queued signals, and the work happens on the
GUI thread. ``corner`` and ``daemonPort`` go in as initial properties, since ``Qt.application.arguments`` here are
the tray app's.
"""

from __future__ import annotations

import logging
from typing import Any

from . import window_path

logger = logging.getLogger("lumitron_host.ui")


def create_hud_host(parent: Any = None) -> Any:
    """An in-process HUD host, or None if the QML does not load (the daemon then launches a process)."""
    from PySide6.QtCore import QObject, QPointF, Qt, QUrl, Signal, Slot
    from PySide6.QtGui import QCursor
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtQuickControls2 import QQuickStyle

    class HudCursor(QObject):
        """``hudCursor.pos()`` in QML: the pointer's global position. Hover tracking misses the pointer leaving
        a window it appeared under, so the HUD checks where the pointer really is (CornerHud.qml hoverCheck)."""

        @Slot(result=QPointF)
        def pos(self) -> QPointF:
            return QPointF(QCursor.pos())

    class InProcessHud(QObject):
        _show_req = Signal(str, int)
        _hide_req = Signal()

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            QQuickStyle.setStyle("Basic")   # as pyside_host: native styles refuse the customised controls
            self._engine = QQmlEngine(self)
            self._cursor = HudCursor(self)
            self._engine.rootContext().setContextProperty("hudCursor", self._cursor)
            self._component = QQmlComponent(self._engine, QUrl.fromLocalFile(str(window_path("corner", "pyside"))),
                                            QQmlComponent.CompilationMode.PreferSynchronous, self)
            self._win: Any = None
            self._show_req.connect(self._do_show, Qt.ConnectionType.QueuedConnection)
            self._hide_req.connect(self._do_hide, Qt.ConnectionType.QueuedConnection)

        @property
        def ready(self) -> bool:
            return self._component.isReady()

        def errors(self) -> str:
            return "; ".join(e.toString() for e in self._component.errors())

        # daemon thread -------------------------------------------------------------------------------------
        def show(self, corner: str, port: int) -> bool:
            self._show_req.emit(corner, int(port))
            return True

        def hide(self) -> None:
            self._hide_req.emit()

        # GUI thread ----------------------------------------------------------------------------------------
        @Slot(str, int)
        def _do_show(self, corner: str, port: int) -> None:
            if self._win is not None:
                return
            win = self._component.createWithInitialProperties({"corner": corner, "daemonPort": port})
            if win is None:
                logger.warning("Corner HUD: could not create the window: %s", self.errors())
                return
            self._win = win

        @Slot()
        def _do_hide(self) -> None:
            win, self._win = self._win, None
            if win is not None:
                win.hide()
                win.deleteLater()

    hud = InProcessHud(parent)
    if not hud.ready:
        logger.warning("Corner HUD: the QML did not load (%s); parking launches a process instead", hud.errors())
        return None
    return hud
