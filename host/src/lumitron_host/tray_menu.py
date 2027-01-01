"""The tray icon and its menu, shared by the Windows desktop app and the Linux tray process.

- Windows (``desktop_app.py``): the daemon runs in the same process; ``TrayActions`` call it directly.
- Linux (``ui/tray.py``): a small PySide6 process the daemon starts; ``HttpTrayActions`` call the daemon's local
  HTTP port. KDE shows ``QSystemTrayIcon`` as a StatusNotifierItem.

``TrayMenu`` is Qt-free (a list of ``MenuItem``) so its wiring is tested without PySide6; ``render_menu`` and
``create_tray`` turn it into Qt objects, taking the Qt classes as arguments (``qt_classes()`` for the real ones).
Standard library only: this module also runs under the system python3 on Linux.
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Protocol

logger = logging.getLogger("lumitron_host.tray")

BRAND_DIR = Path(__file__).resolve().parent / "lumitron_assets" / "brand"
# lumitron-<n>.png, rendered from brand/lumitron.svg by tools/render_brand.sh
ICON_SIZES = (16, 22, 24, 32, 48, 64, 128, 256)
TOOLTIP = "Lumitron"
# config.CORNER_POSITIONS + "none", in the Settings tab's order (config.py is not imported: it pulls in oslayer)
CORNER_CHOICES = (("top-left", "Top-left"), ("top-right", "Top-right"), ("bottom-left", "Bottom-left"),
                  ("bottom-right", "Bottom-right"), ("none", "None"))


class TrayActions(Protocol):
    def open_manager(self) -> None: ...

    def corner(self) -> str | None:
        """The current corner choice (a position or ``"none"``); None while it can't be read (daemon down)."""

    def set_corner(self, choice: str) -> None: ...

    def quit(self) -> None: ...

    def restart_app(self) -> None:
        """Restart the PC app (Linux: the systemd service, which brings the tray back; Windows: a new copy)."""

    def restart_panel(self) -> None:
        """Restart the panel over its USB cable (raw REPL reset; never DTR/RTS)."""

    def hard_restart_panel(self) -> None:
        """Hardware-reset the panel over USB via esptool (recovers ROM download mode)."""


@dataclass
class MenuItem:
    text: str = ""
    on_trigger: Callable[[bool], None] | None = None   # gets the action's checked state
    checked: Callable[[], bool] | None = None          # set: a checkable item, re-read each time the menu opens
    enabled: Callable[[], bool] | None = None          # re-read each time the menu opens
    group: str = ""                                    # checkable items sharing a group are exclusive (radio)
    children: list[MenuItem] = field(default_factory=list)
    separator: bool = False


class TrayMenu:
    """What the menu holds. ``refresh()`` reads the daemon's state once per opening; the items' callables read
    that snapshot."""

    def __init__(self, actions: TrayActions, autostart: Any = None):
        self.actions = actions
        self.autostart = autostart
        self._corner: str | None = None
        self._can_grab: bool = False
        self.items: list[MenuItem] = self._build()

    def refresh(self) -> None:
        try:
            self._corner = self.actions.corner()
        except Exception as e:  # noqa: BLE001
            logger.debug("Tray: reading the corner failed: %s", e)
            self._corner = None
        can_grab = getattr(self.actions, "can_grab", None)
        if callable(can_grab):
            try:
                self._can_grab = bool(can_grab())
            except Exception as e:  # noqa: BLE001
                logger.debug("Tray: reading can_grab failed: %s", e)
                self._can_grab = False
        else:
            self._can_grab = False

    def _build(self) -> list[MenuItem]:
        items = [MenuItem("Open Lumitron", on_trigger=lambda _c: self.actions.open_manager())]
        if callable(getattr(self.actions, "grab_image", None)):
            items.append(MenuItem(
                "Save image",
                enabled=lambda: self._can_grab,
                on_trigger=lambda _c: self.actions.grab_image(),
            ))
        if callable(getattr(self.actions, "paste_image", None)):
            items.append(MenuItem(
                "Paste image",
                on_trigger=lambda _c: self.actions.paste_image(),
            ))
        corner = MenuItem("Hot corner", enabled=lambda: self._corner is not None)
        for value, label in CORNER_CHOICES:
            corner.children.append(MenuItem(
                label, group="corner",
                checked=lambda v=value: self._corner == v,
                on_trigger=lambda _c, v=value: self._pick_corner(v),
            ))
        items.append(corner)
        if self.autostart is not None:
            items.append(MenuItem("Start at login", checked=self._login_enabled, on_trigger=self._toggle_login))
        items.append(MenuItem(separator=True))
        # Recovery without Task Manager or a terminal: the panel over its USB cable, or the PC app itself.
        items.append(MenuItem("Restart panel", on_trigger=lambda _c: self.actions.restart_panel()))
        if callable(getattr(self.actions, "hard_restart_panel", None)):
            items.append(MenuItem("Hard restart panel", on_trigger=lambda _c: self.actions.hard_restart_panel()))
        items.append(MenuItem("Restart Lumitron (PC app)", on_trigger=lambda _c: self.actions.restart_app()))
        items.append(MenuItem("Quit Lumitron", on_trigger=lambda _c: self.actions.quit()))
        return items

    def _pick_corner(self, value: str) -> None:
        self._corner = value
        self.actions.set_corner(value)

    def _login_enabled(self) -> bool:
        try:
            return bool(self.autostart.is_enabled())
        except Exception as e:  # noqa: BLE001
            logger.debug("Start at login: %s", e)
            return False

    def _toggle_login(self, on: bool) -> None:
        try:
            if on:
                self.autostart.enable(start_now=False)
            else:
                self.autostart.disable()
        except Exception as e:  # noqa: BLE001
            logger.warning("Start at login: %s", e)


def qt_classes() -> SimpleNamespace:
    from PySide6.QtGui import QAction, QActionGroup, QIcon
    from PySide6.QtWidgets import QMenu, QSystemTrayIcon

    return SimpleNamespace(QMenu=QMenu, QAction=QAction, QActionGroup=QActionGroup, QIcon=QIcon,
                           QSystemTrayIcon=QSystemTrayIcon)


def render_menu(model: TrayMenu, qt: Any) -> Any:
    """A ``QMenu`` for ``model``; it refreshes the model and the check marks each time it opens."""
    menu = qt.QMenu()
    live: list[tuple[Any, MenuItem]] = []
    groups: dict[tuple[int, str], Any] = {}

    def add(parent: Any, items: list[MenuItem]) -> None:
        for item in items:
            if item.separator:
                parent.addSeparator()
                continue
            if item.children:
                sub = parent.addMenu(item.text)
                add(sub, item.children)
                live.append((sub, item))
                continue
            act = qt.QAction(item.text, parent)
            if item.checked is not None:
                act.setCheckable(True)
                act.setChecked(bool(item.checked()))
            if item.group:
                key = (id(parent), item.group)
                if key not in groups:
                    groups[key] = qt.QActionGroup(parent)
                    groups[key].setExclusive(True)
                groups[key].addAction(act)
            if item.on_trigger is not None:
                act.triggered.connect(item.on_trigger)
            parent.addAction(act)
            live.append((act, item))

    add(menu, model.items)

    def about_to_show() -> None:
        model.refresh()
        for obj, item in live:
            if item.enabled is not None:
                obj.setEnabled(bool(item.enabled()))
            if item.checked is not None:
                # No blockSignals: QActionGroup keeps exclusivity through QAction.changed, and setChecked()
                # never emits triggered(), which is all the items listen to.
                obj.setChecked(bool(item.checked()))

    menu.aboutToShow.connect(about_to_show)
    menu._lumitron_refresh = about_to_show  # tests and callers may refresh without opening it
    return menu


def app_icon(qt: Any) -> Any:
    """The Lumitron logo as a QIcon holding every rendered size, so each tray / window size gets its own drawing."""
    files = [f for f in (BRAND_DIR / f"lumitron-{n}.png" for n in ICON_SIZES) if f.exists()]
    if not files:
        return qt.QIcon()
    icon = qt.QIcon(str(files[0]))
    add = getattr(icon, "addFile", None)
    if add is not None:
        for f in files[1:]:
            add(str(f))
    return icon


def create_tray(app: Any, model: TrayMenu, qt: Any) -> tuple[Any, Any]:
    """The tray icon with ``model``'s menu; a left click (or double click) opens the Manager. Not shown yet."""
    tray = qt.QSystemTrayIcon(app_icon(qt), app)
    tray.setToolTip(TOOLTIP)
    menu = render_menu(model, qt)
    tray.setContextMenu(menu)
    reasons = (qt.QSystemTrayIcon.ActivationReason.Trigger, qt.QSystemTrayIcon.ActivationReason.DoubleClick)
    tray.activated.connect(lambda reason: model.actions.open_manager() if reason in reasons else None)
    return tray, menu


class HttpTrayActions:
    """``TrayActions`` over the daemon's loopback HTTP port (the Linux tray process). Clicks never block the
    menu: they run on a short-lived thread. ``corner()`` is read when the menu opens, with a short timeout."""

    def __init__(self, port: int, on_quit: Callable[[], None] | None = None, opener: Callable[..., Any] | None = None,
                 spawn: Callable[[Callable[[], None]], None] | None = None):
        self.base = f"http://127.0.0.1:{int(port)}"
        self.on_quit = on_quit
        self._open = opener or urllib.request.urlopen
        self._spawn = spawn or (lambda fn: threading.Thread(target=fn, name="lumitron-tray-call", daemon=True).start())

    def request(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None,
                timeout: float = 5.0) -> Any:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        hdrs = {"X-Lumitron": "tray", **(headers or {})}
        for k, v in hdrs.items():
            req.add_header(k, v)
        with self._open(req, timeout=timeout) as resp:
            raw = resp.read()
        try:
            return json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            return None

    def _fire(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None,
              then: Callable[[], None] | None = None) -> None:
        def run() -> None:
            try:
                self.request(method, path, body, headers)
            except Exception as e:  # noqa: BLE001 - daemon starting or stopping
                logger.warning("Tray: %s %s failed: %s", method, path, e)
            if then is not None:
                then()

        self._spawn(run)

    def open_manager(self) -> None:
        self._fire("POST", "/lumitron/ui", {})

    def corner(self) -> str | None:
        try:
            data = self.request("GET", "/config", timeout=1.5)
        except Exception as e:  # noqa: BLE001
            logger.debug("Tray: GET /config failed: %s", e)
            return None
        value = data.get("corner") if isinstance(data, dict) else None
        return value if isinstance(value, str) else None

    def set_corner(self, choice: str) -> None:
        self._fire("GET", "/config?corner=" + urllib.parse.quote(choice))

    def quit(self) -> None:
        self._fire("POST", "/quit", {}, {"X-Lumitron": "quit"}, then=self.on_quit)

    def restart_app(self) -> None:
        # systemd stops the daemon (and this tray with it) and starts it again; the daemon starts a new tray.
        self._fire("POST", "/restart", {}, {"X-Lumitron": "restart"})

    def restart_panel(self) -> None:
        self._fire("POST", "/panel-restart", {}, {"X-Lumitron": "panel-restart"})

    def hard_restart_panel(self) -> None:
        self._fire("POST", "/panel-hard-restart", {}, {"X-Lumitron": "panel-hard-restart"})

    def can_grab(self) -> bool:
        try:
            data = self.request("GET", "/screen", timeout=1.5)
        except Exception as e:  # noqa: BLE001
            logger.debug("Tray: GET /screen failed: %s", e)
            return False
        return bool(data.get("can_grab")) if isinstance(data, dict) else False

    def grab_image(self) -> None:
        self._fire("POST", "/lumitron/recent/grab", {}, {"X-Lumitron": "recent"})

    def paste_image(self) -> None:
        self._fire("POST", "/lumitron/images/open", {"clipboard": True, "notify": True}, {"X-Lumitron": "open"})

    def alive(self) -> bool:
        try:
            self.request("GET", "/dim-state", timeout=2.0)
            return True
        except Exception:  # noqa: BLE001
            return False
