"""UI launcher (lumitron_host.ui): qml6 argv, KDE isolation, and headless PySide6 loads of every window."""

from __future__ import annotations

import importlib.util
import os
import socket
import subprocess
import sys
import unittest
from unittest import mock

from lumitron_host import ui

PKG = ui.PKG_DIR
HAVE_PYSIDE = importlib.util.find_spec("PySide6") is not None


def _closed_port() -> int:
    """A loopback port nothing listens on, so the QML's HTTP polls fail fast (never a live daemon)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class HostChoice(unittest.TestCase):
    def test_default_per_platform(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ui.HOST_ENV, None)
            with mock.patch.object(ui.sys, "platform", "linux"):
                self.assertEqual(ui.host_kind(), "qml6")
            with mock.patch.object(ui.sys, "platform", "win32"):
                self.assertEqual(ui.host_kind(), "pyside")

    def test_env_override_and_validation(self) -> None:
        with mock.patch.dict(os.environ, {ui.HOST_ENV: " PySide "}):
            self.assertEqual(ui.host_kind(), "pyside")
        with mock.patch.dict(os.environ, {ui.HOST_ENV: "gtk"}):
            with self.assertRaises(ValueError):
                ui.host_kind()


class Argv(unittest.TestCase):
    def test_qml6_argv_matches_the_historical_commands(self) -> None:
        self.assertEqual(ui.qml_argv("corner", host="qml6"), ["qml6", str(PKG / "corner_popup.qml")])
        self.assertEqual(ui.qml_argv("overlay", host="qml6"), ["qml6", str(PKG / "screen_overlay.qml")])
        self.assertEqual(
            ui.systemd_unit_argv("lumitron-ui", "manager", ["--tab", "settings"], host="qml6"),
            ["systemd-run", "--user", "--collect", "--quiet", "--unit=lumitron-ui",
             "qml6", str(PKG / "lumitron_manager.qml"), "--", "--tab", "settings"],
        )
        self.assertEqual(ui.systemd_unit_argv("lumitron-ui", "manager", host="qml6")[-1],
                         str(PKG / "lumitron_manager.qml"))

    def test_pyside_argv(self) -> None:
        self.assertEqual(ui.qml_argv("manager", ["--tab", "scenes"], host="pyside"),
                         [sys.executable, "-m", "lumitron_host.ui.pyside_host", "manager", "--tab", "scenes"])
        self.assertEqual(ui.window_path("corner", "pyside"), PKG / "qml" / "plain" / "corner_popup.qml")
        with self.assertRaises(ValueError):
            ui.qml_argv("nope", host="qml6")

    def test_every_window_file_exists(self) -> None:
        for window in ui.WINDOWS:
            for host in ui.HOSTS:
                self.assertTrue(ui.window_path(window, host).is_file(), (window, host))


class KdeIsolation(unittest.TestCase):
    LAYER_SHELL_WRAPPERS = {PKG / "corner_popup.qml", PKG / "screen_overlay.qml"}

    def test_org_kde_only_in_the_linux_wrappers(self) -> None:
        qml_files = sorted(PKG.glob("*.qml")) + sorted((PKG / "qml").rglob("*.qml"))
        self.assertGreater(len(qml_files), 10)
        users = {p for p in qml_files if "org.kde" in p.read_text(encoding="utf-8")}
        self.assertEqual(users, self.LAYER_SHELL_WRAPPERS)


@unittest.skipUnless(HAVE_PYSIDE, "PySide6 not installed (uv sync --extra ui)")
class PySideLoads(unittest.TestCase):
    """Each top-level window loads in the PySide6 engine with no QML warnings or errors."""

    def _check(self, window: str, args: list[str]) -> None:
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software")
        env.pop(ui.HOST_ENV, None)
        r = subprocess.run(
            [sys.executable, "-m", "lumitron_host.ui.pyside_host", window, *args, "--check-ms", "600"],
            env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r.returncode, 0, f"{window}: rc={r.returncode}\n{r.stderr[-3000:]}")
        self.assertNotIn("QML:", r.stderr)

    def test_manager(self) -> None:
        self._check("manager", ["--api", f"http://127.0.0.1:{_closed_port()}", "--tab", "settings"])

    def test_corner_hud(self) -> None:
        self._check("corner", ["--port", str(_closed_port())])

    def test_screen_selector(self) -> None:
        self._check("overlay", ["--port", str(_closed_port())])


if __name__ == "__main__":
    unittest.main()
