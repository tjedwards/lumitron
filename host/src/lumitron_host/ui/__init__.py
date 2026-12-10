"""How the QML windows (Manager, corner HUD, screen selector) are launched.

Two hosts run the same QML:

- ``qml6``: the system Qt runtime. Linux default; the HUD and selector get KDE layer-shell
  surfaces through the Linux-only wrappers ``corner_popup.qml`` / ``screen_overlay.qml``.
- ``pyside``: :mod:`lumitron_host.ui.pyside_host`, a PySide6 ``QQmlApplicationEngine``
  (``uv sync --extra ui``). It loads the plain-window wrappers under ``qml/plain/``. The only
  host on Windows; opt-in on Linux with ``LUMITRON_UI_HOST=pyside``.

Stdlib only: PySide6 is imported by ``pyside_host`` alone.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Sequence

PKG_DIR = Path(__file__).resolve().parent.parent
HOST_ENV = "LUMITRON_UI_HOST"
HOSTS = ("qml6", "pyside")

# window -> (qml6 file, pyside file). The qml6 files are the historical top-level paths.
WINDOWS: dict[str, tuple[Path, Path]] = {
    "manager": (PKG_DIR / "lumitron_manager.qml", PKG_DIR / "lumitron_manager.qml"),
    "corner": (PKG_DIR / "corner_popup.qml", PKG_DIR / "qml" / "plain" / "corner_popup.qml"),
    "overlay": (PKG_DIR / "screen_overlay.qml", PKG_DIR / "qml" / "plain" / "screen_overlay.qml"),
}


def host_kind() -> str:
    """``LUMITRON_UI_HOST`` if set (``qml6`` | ``pyside``), else ``qml6`` on Linux and ``pyside`` elsewhere.

    Linux does not probe for ``qml6``: a missing runtime fails at launch exactly as before.
    """
    raw = os.environ.get(HOST_ENV, "").strip().lower()
    if raw:
        if raw not in HOSTS:
            raise ValueError(f"{HOST_ENV}={raw!r}: expected one of {', '.join(HOSTS)}")
        return raw
    return "qml6" if sys.platform.startswith("linux") else "pyside"


def window_path(window: str, host: str | None = None) -> Path:
    """The QML file ``host`` loads for ``window``."""
    qml6_path, pyside_path = WINDOWS[window]
    return qml6_path if (host or host_kind()) == "qml6" else pyside_path


def qml_argv(window: str, args: Sequence[str] = (), host: str | None = None) -> list[str]:
    """argv that opens ``window`` (``manager`` | ``corner`` | ``overlay``) with QML-side ``args``.

    qml6:   ``qml6 <file> [-- args...]`` (the QML reads ``Qt.application.arguments``)
    pyside: ``<python> -m lumitron_host.ui.pyside_host <window> [args...]``
    """
    host = host or host_kind()
    if window not in WINDOWS:
        raise ValueError(f"unknown UI window {window!r}")
    if host == "qml6":
        argv = ["qml6", str(window_path(window, host))]
        return argv + ["--", *args] if args else argv
    return [sys.executable, "-m", "lumitron_host.ui.pyside_host", window, *args]


def systemd_unit_argv(unit: str, window: str, args: Sequence[str] = (), host: str | None = None) -> list[str]:
    """Linux only: run ``window`` as a transient user unit (single instance, outlives the caller)."""
    return ["systemd-run", "--user", "--collect", "--quiet", f"--unit={unit}", *qml_argv(window, args, host)]
