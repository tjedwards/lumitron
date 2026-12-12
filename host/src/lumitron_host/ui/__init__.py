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


def _check(window: str, host: str | None) -> str:
    if window not in WINDOWS:
        raise ValueError(f"unknown UI window {window!r}")
    host = host or host_kind()
    if host not in HOSTS:
        raise ValueError(f"unknown UI host {host!r}: expected one of {', '.join(HOSTS)}")
    return host


def window_path(window: str, host: str | None = None) -> Path:
    """The QML file ``host`` loads for ``window``."""
    host = _check(window, host)
    qml6_path, pyside_path = WINDOWS[window]
    return qml6_path if host == "qml6" else pyside_path


def _gui_python() -> str:
    """The interpreter for the PySide6 host: pythonw.exe on Windows (no console window flash)."""
    exe = Path(sys.executable)
    if sys.platform == "win32" and exe.name.lower() == "python.exe":
        windowed = exe.with_name("pythonw.exe")
        if windowed.is_file():
            return str(windowed)
    return sys.executable


def qml_argv(window: str, args: Sequence[str] = (), host: str | None = None) -> list[str]:
    """argv that opens ``window`` (``manager`` | ``corner`` | ``overlay``) with QML-side ``args``.

    qml6:   ``qml6 <file> [-- args...]`` (the QML reads ``Qt.application.arguments``)
    pyside: ``<python> -m lumitron_host.ui.pyside_host <window> [args...]`` (pythonw.exe on Windows);
            frozen app: ``Lumitron.exe --ui-host <window> [args...]``
    """
    host = _check(window, host)
    if host == "qml6":
        argv = ["qml6", str(window_path(window, host))]
        return argv + ["--", *args] if args else argv
    if getattr(sys, "frozen", False):  # PyInstaller app: no `-m`; Lumitron.exe dispatches --ui-host itself
        return [sys.executable, "--ui-host", window, *args]
    return [_gui_python(), "-m", "lumitron_host.ui.pyside_host", window, *args]


def spawn_kwargs() -> dict[str, object]:
    """Extra subprocess arguments for a UI process: on Windows no console window and its own process group
    (so a Ctrl+C in the daemon's console doesn't take the window down). Empty elsewhere."""
    if sys.platform != "win32":
        return {}
    import subprocess

    return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}


def systemd_unit_argv(unit: str, window: str, args: Sequence[str] = (), host: str | None = None) -> list[str]:
    """Linux only: run ``window`` as a transient user unit (single instance, outlives the caller)."""
    return ["systemd-run", "--user", "--collect", "--quiet", f"--unit={unit}", *qml_argv(window, args, host)]


# --- Linux tray icon (lumitron_host.ui.tray): one PySide6 process per user session, started by the daemon ---

TRAY_UNIT = "lumitron-tray"


def _has_pyside(python: str) -> bool:
    import subprocess

    try:
        res = subprocess.run([python, "-c", "import PySide6.QtWidgets"], check=False, capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0


def pyside_python(fallback: str | None = None, probe=_has_pyside) -> str | None:
    """An interpreter that can import PySide6: this one (the ``ui`` extra), else ``fallback`` (the system python3,
    ``[screen] python``, which distributions ship PySide6 for), else None."""
    import importlib.util

    if importlib.util.find_spec("PySide6") is not None:
        return sys.executable
    if fallback and fallback != sys.executable and probe(fallback):
        return fallback
    return None


def tray_argv(python: str, port: int) -> list[str]:
    """The tray process. Under another interpreter than ours (the system python3) this package's directory is
    appended to ``sys.path``, not prepended with PYTHONPATH: it may be a venv's site-packages, whose compiled
    modules must not shadow that Python's own (the tray imports only the standard library and PySide6)."""
    args = ["--port", str(int(port))]
    if python == sys.executable:
        return [python, "-m", "lumitron_host.ui.tray", *args]
    boot = (f"import runpy, sys; sys.path.append({str(PKG_DIR.parent)!r}); "
            "sys.argv[0] = 'lumitron-tray'; runpy.run_module('lumitron_host.ui.tray', run_name='__main__')")
    return [python, "-c", boot, *args]


def tray_unit_argv(python: str, port: int) -> list[str]:
    """``tray_argv`` as the transient user unit ``lumitron-tray``: systemd refuses a second one, so there is
    never more than one icon in the session, and it outlives a daemon restart."""
    return ["systemd-run", "--user", "--collect", "--quiet", f"--unit={TRAY_UNIT}", *tray_argv(python, port)]
