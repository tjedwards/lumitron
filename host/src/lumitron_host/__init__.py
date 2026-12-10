"""Lumitron PC companion: drives the Lumitron LED panel from a Linux desktop (KDE Plasma, Wayland).

The CLI entry point is `lumitron_host.cli:main`. Importing this package stays cheap and platform-neutral;
Linux-only dependencies (dbus-fast, GStreamer, KWin) are imported by the modules that need them.
"""


def main(argv=None):
    from .cli import main as _main

    return _main(argv)


__all__ = ["main"]
