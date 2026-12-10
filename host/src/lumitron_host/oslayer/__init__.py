"""Operating-system layer: picks the implementation for this OS (Linux today, Windows stubs).

Named ``oslayer`` (not ``platform``) so it never shadows the stdlib module. Platform packages are
imported lazily inside ``select()``, so importing this package (or anything that uses it) never pulls in
``dbus_fast`` / ``/proc`` code on Windows.

    from lumitron_host import oslayer
    layer = oslayer.current()          # memoised for sys.platform
    layer.paths.config_dir
"""

from __future__ import annotations

import sys

from .base import Capabilities, OsLayer

_current: OsLayer | None = None


def select(platform: str) -> OsLayer:
    """A fresh OS layer for ``platform`` (a ``sys.platform`` value)."""
    if platform.startswith("linux"):
        from .linux import LinuxLayer

        return LinuxLayer()
    if platform == "win32":
        from .windows import WindowsLayer

        return WindowsLayer()
    from .null import NullLayer

    return NullLayer()


def current() -> OsLayer:
    """The process-wide OS layer for this machine."""
    global _current
    if _current is None:
        _current = select(sys.platform)
    return _current


def set_current(layer: OsLayer | None) -> None:
    """Replace (or with None, reset) the process-wide layer; for tests."""
    global _current
    _current = layer


__all__ = ["Capabilities", "OsLayer", "current", "select", "set_current"]
