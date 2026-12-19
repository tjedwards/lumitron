"""Entry point of the frozen Windows app (PyInstaller, `Lumitron.exe`). See RELEASING.md.

    Lumitron.exe                       the desktop app: tray icon + the daemon in-process (lumitron_host.desktop_app).
                                       Holds the single-instance mutex and runs a scheduled update before anything
                                       else starts. A second start raises the Manager of the running one instead.
    Lumitron.exe --ui-host <window> .. a QML window (lumitron_host.ui.pyside_host): `python -m` is not available
                                       in a frozen app
    Lumitron.exe --screen-worker ..    the screen-mirror worker (lumitron_host.oslayer.windows.screen_worker)
    Lumitron.exe <cli args>            the `lumitron` CLI (never installs updates)
"""

import json
import os
import sys
import time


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


_HARD_EXIT = [False]  # the tray app path ends with os._exit (see main)
RESTART_FLAG = "--restart-wait"   # keep in step with desktop_app.RESTART_FLAG
RESTART_WAIT_S = 30.0             # the old copy's STOP_GRACE_S (10 s) plus interpreter shutdown, with margin


def _exit(rc):
    """End the process. After the tray app: flush logs and leave at once (os._exit), so no non-daemon thread
    (asyncio.to_thread workers) or atexit hook keeps Lumitron.exe alive after the daemon has stopped."""
    if not _HARD_EXIT[0]:
        sys.exit(rc)
    import logging
    import os

    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None:
                stream.flush()
        except Exception:  # noqa: BLE001
            pass
    os._exit(rc if isinstance(rc, int) else 1)


def _raise_running_app():
    """Ask the running instance's daemon to show the Manager (POST /lumitron/ui on its loopback port)."""
    import urllib.request

    try:
        from lumitron_host.oslayer.windows.adapters import allow_foreground

        allow_foreground()  # we were just started by the user: let the Manager come to the front
    except Exception:  # noqa: BLE001
        pass
    try:
        from lumitron_host.config import AppConfig

        port = AppConfig.load().corner.http_port
        req = urllib.request.Request(f"http://127.0.0.1:{port}/lumitron/ui", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "X-Lumitron": "app"})
        urllib.request.urlopen(req, timeout=3).close()
    except Exception:  # noqa: BLE001 - nothing to raise, or the other instance is still starting / exiting
        pass


def _notify_non_png(path):
    """Best-effort toast when a non-PNG file is dropped onto Lumitron.exe."""
    try:
        import asyncio

        from lumitron_host import oslayer

        layer = oslayer.current()
        prepare = getattr(layer, "prepare_app", None)
        if prepare is not None:
            prepare()
        asyncio.run(layer.notifier().notify("Lumitron", "Lumitron opens .png images only"))
    except Exception:  # noqa: BLE001
        pass


def _forward_open_image(path, timeout_s=10.0):
    """Forward a dropped/opened .png file to the running daemon (POST /lumitron/images/open)."""
    import urllib.error
    import urllib.request

    try:
        from lumitron_host.oslayer.windows.adapters import allow_foreground

        allow_foreground()
    except Exception:  # noqa: BLE001
        pass
    try:
        from lumitron_host.config import AppConfig

        port = AppConfig.load().corner.http_port
    except Exception:  # noqa: BLE001
        port = 49152
    payload = json.dumps({"path": os.path.abspath(path), "notify": True}).encode("utf-8")
    url = f"http://127.0.0.1:{port}/lumitron/images/open"
    deadline = time.monotonic() + timeout_s
    while True:
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json", "X-Lumitron": "open"},
        )
        try:
            urllib.request.urlopen(req, timeout=5).close()
            return True
        except urllib.error.HTTPError:
            # The daemon answered and handled notify=True itself; do not retry.
            return True
        except Exception:  # noqa: BLE001 - daemon may still be starting
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.25)


SELFCHECK_MODULES = (
    "serial", "serial.tools.list_ports", "serial.tools.list_ports_windows",   # "Set up panel over USB"
    "monitorcontrol", "monitorcontrol.vcp.vcp_windows",                       # DDC/CI brightness
    "lumitron_host.panel_usb", "lumitron_host.displays.ddc_enum", "lumitron_host.host_update",
    "lumitron_host.imagefile", "lumitron_host.recent", "lumitron_host.image_ops", "lumitron_host.image_cmd",
    "windows_toasts", "mss",
    "lumitron_host.panel_install", "esptool", "esptool.cmds", "esptool.targets.esp32s3",   # blank-board install
)
# Data files the frozen app needs for a blank-board install: the panel's boot layer and esptool's ESP32-S3 stub.
SELFCHECK_DATA = (
    ("lumitron_host", "lumitron_assets/panel_boot/slotboot.py"),
    ("lumitron_host", "lumitron_assets/panel_boot/boot.py"),
    ("lumitron_host", "lumitron_assets/panel_boot/main.py"),
    ("esptool", "targets/stub_flasher/1/esp32s3.json"),
)


def _selfcheck(argv):
    """`Lumitron.exe --selfcheck [report.txt]`: import the lazily loaded modules PyInstaller can miss and list the
    serial ports, so the release job catches a frozen app that can't do USB setup or DDC. Exit 0 when all import."""
    import importlib

    lines, bad = [], 0
    for name in SELFCHECK_MODULES:
        try:
            importlib.import_module(name)
            lines.append("ok   " + name)
        except Exception as e:  # noqa: BLE001
            bad += 1
            lines.append("FAIL %s: %r" % (name, e))
    from importlib import resources

    for pkg, rel in SELFCHECK_DATA:
        try:
            ok = resources.files(pkg).joinpath(rel).is_file()
        except Exception:  # noqa: BLE001
            ok = False
        bad += not ok
        lines.append(("ok   " if ok else "FAIL missing ") + pkg + "/" + rel)
    if not bad:
        try:
            import serial.tools.list_ports

            lines.append("ok   comports: %d" % len(serial.tools.list_ports.comports()))
        except Exception as e:  # noqa: BLE001
            bad += 1
            lines.append("FAIL comports: %r" % (e,))
    text = "\n".join(lines) + "\n"
    if argv:
        with open(argv[0], "w", encoding="utf-8") as f:  # windowed exe: no console to print to
            f.write(text)
    elif sys.stdout is not None:
        sys.stdout.write(text)
    return 1 if bad else 0


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    if len(argv) > 1 and argv[1] == "--selfcheck":
        return _selfcheck(argv[2:])
    if len(argv) > 1 and argv[1] == "--ui-host":
        from lumitron_host.ui import pyside_host
        return pyside_host.main([argv[0], *argv[2:]])
    if len(argv) > 1 and argv[1] == "--screen-worker":
        from lumitron_host.oslayer.windows import screen_worker
        return screen_worker.main(argv[2:])
    restarting = len(argv) > 1 and argv[1] == RESTART_FLAG   # tray "Restart Lumitron": the old copy is exiting
    if restarting:
        argv = [argv[0], *argv[2:]]

    # Drop onto Lumitron.exe / shortcut, or Windows "Open with": a single existing regular file path
    open_path = None
    if not restarting and len(argv) == 2 and not argv[1].startswith("-") and os.path.isfile(argv[1]):
        if not argv[1].lower().endswith(".png"):
            _notify_non_png(argv[1])
            return 1
        open_path = os.path.abspath(argv[1])
    elif len(argv) > 1 and argv[1:] != ["--debug"]:
        from lumitron_host.cli import main as cli_main
        return cli_main(argv[1:])

    handle, primary = _hold_app_mutex()
    deadline = time.monotonic() + RESTART_WAIT_S
    while restarting and not primary and time.monotonic() < deadline:
        _release_mutex(handle)   # wait for the old copy to be gone (the kernel drops its mutex then)
        time.sleep(0.25)
        handle, primary = _hold_app_mutex()
    if not primary:
        _release_mutex(handle)
        if open_path is not None:
            _forward_open_image(open_path)
        else:
            _raise_running_app()
        return 0
    if open_path is None:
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
    from lumitron_host import desktop_app

    # Returns when the daemon stops: tray Quit, an "Update now" that started the installer
    # (HostUpdateSource.on_restart), the session ending, or a crash. The mutex stays held until the process is
    # gone (the kernel releases it): closing it earlier would let the installer start replacing files while
    # interpreter shutdown still waits on worker threads (an update check can take 15 s).
    _HARD_EXIT[0] = True
    if open_path is not None:
        return desktop_app.run([], open_path=open_path)
    return desktop_app.run(argv[1:])


if __name__ == "__main__":
    _exit(main())
