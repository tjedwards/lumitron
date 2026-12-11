"""Entry point of the frozen Windows app (PyInstaller, `Lumitron.exe`). See RELEASING.md.

    Lumitron.exe                       the desktop app (today: the Manager window; the tray + daemon come with the
                                       Windows port, wave D). Holds the single-instance mutex and runs a scheduled
                                       update before anything else starts.
    Lumitron.exe --ui-host <window> .. a QML window (lumitron_host.ui.pyside_host): `python -m` is not available
                                       in a frozen app
    Lumitron.exe <cli args>            the `lumitron` CLI (never installs updates)
"""

import sys


def _hold_app_mutex():
    """Create the named mutex the installer waits on. Returns (handle, is_primary)."""
    if sys.platform != "win32":
        return None, True
    import ctypes
    from ctypes import wintypes

    from lumitron_host.host_update import APP_MUTEX

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    handle = kernel32.CreateMutexW(None, False, APP_MUTEX)
    already = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    return handle, bool(handle) and not already


def _release_mutex(handle):
    if handle:
        import ctypes
        from ctypes import wintypes

        close = ctypes.WinDLL("kernel32").CloseHandle
        close.argtypes = (wintypes.HANDLE,)
        close.restype = wintypes.BOOL
        close(handle)


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    if len(argv) > 1 and argv[1] == "--ui-host":
        from lumitron_host.ui import pyside_host
        return pyside_host.main([argv[0], *argv[2:]])
    if len(argv) > 1:
        from lumitron_host.cli import main as cli_main
        return cli_main(argv[1:])

    handle, primary = _hold_app_mutex()
    if not primary:
        _release_mutex(handle)
        return 0  # already running (wave D: raise the existing window instead)
    from lumitron_host import host_update
    try:
        host_update.prune()
        res = host_update.apply_pending_at_startup(is_primary=True)
    except Exception:  # noqa: BLE001 - an update problem must never stop the app from starting
        res = None
    if res is not None and res.kind == "restarting":
        # Exit at once. The mutex is released by the kernel when this process is gone (not before), which is
        # what the installer waits for before it replaces files; it then relaunches us.
        return 0
    from lumitron_host.ui import pyside_host
    try:
        return pyside_host.main([argv[0], "manager"])
    finally:
        _release_mutex(handle)


if __name__ == "__main__":
    sys.exit(main())
