"""UI launcher (lumitron_host.ui): qml6 argv, KDE isolation, and headless PySide6 loads of every window."""

from __future__ import annotations

import importlib.util
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lumitron_host import ui

PKG = ui.PKG_DIR
HAVE_PYSIDE = importlib.util.find_spec("PySide6") is not None


# Windows answers a closed loopback port only after SYN retries (~2 s): wait for the first poll.
CHECK_MS = "2500" if sys.platform == "win32" else "600"


def _run_host(args: list[str] | None, code: str | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software")
    for key in (ui.HOST_ENV, "QT_QUICK_CONTROLS_STYLE"):
        env.pop(key, None)
    argv = [sys.executable, "-c", code] if code else [sys.executable, "-m", "lumitron_host.ui.pyside_host", *(args or [])]
    return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)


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
                         [ui._gui_python(), "-m", "lumitron_host.ui.pyside_host", "manager", "--tab", "scenes"])
        self.assertEqual(ui.window_path("corner", "pyside"), PKG / "qml" / "plain" / "corner_popup.qml")
        with self.assertRaises(ValueError):
            ui.qml_argv("nope", host="qml6")
        with self.assertRaises(ValueError):
            ui.window_path("nope", "qml6")
        with self.assertRaises(ValueError):
            ui.qml_argv("manager", host="bogus")

    def test_pyside_host_args(self) -> None:
        from lumitron_host.ui.pyside_host import _split_args

        self.assertEqual(_split_args(["manager", "--", "--tab", "settings"]), ("manager", ["--tab", "settings"], None))
        self.assertEqual(_split_args(["corner", "--port", "5", "--check-ms", "300"]), ("corner", ["--port", "5"], 300))
        for bad in ([], ["nope"], ["overlay", "--check-ms"], ["overlay", "--check-ms", "x"]):
            with self.assertRaises(SystemExit):
                _split_args(bad)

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


class UserFacingQml(unittest.TestCase):
    """Recipient-facing QML keeps TV controls gated and avoids developer terms."""

    def test_corner_hud_gates_tv_controls_on_backend_and_caps(self) -> None:
        hud = (PKG / "qml" / "lumitron" / "CornerHud.qml").read_text(encoding="utf-8")
        self.assertIn('s.display_backend || ""', hud)
        self.assertIn("s.display_caps", hud)
        self.assertIn('hasTvBackend: displayBackend === "lg_webos"', hud)
        self.assertIn("visible: win.hasTvBackend", hud)
        self.assertIn('visible: win.hasTvBackend && win.hasDisplayCap("volume")', hud)
        self.assertIn('visible: win.hasTvBackend && win.hasDisplayCap("panel_blank")', hud)
        self.assertIn('visible: win.hasTvBackend && win.hasDisplayCap("standby")', hud)
        self.assertIn('enabled: win.hasTvBackend && win.hasDisplayCap("standby")', hud)
        self.assertIn('"No audio outputs detected"', hud)
        self.assertIn('"Lumitron isn\'t responding"', hud)

    def test_user_strings_avoid_daemon_pipewire_and_config_filenames(self) -> None:
        files = [
            PKG / "qml" / "lumitron" / "CornerHud.qml",
            PKG / "qml" / "lumitron" / "Store.qml",
            PKG / "lumitron_manager.qml",
        ]
        for path in files:
            text = path.read_text(encoding="utf-8")
            literals = re.findall(r'"((?:\\.|[^"\\])*)"', text)
            for lit in literals:
                low = lit.lower()
                self.assertNotIn("daemon", low, (path.name, lit))
                self.assertNotIn("pipewire", low, (path.name, lit))
                self.assertNotIn("lumitron.json", low, (path.name, lit))
        store = (PKG / "qml" / "lumitron" / "Store.qml").read_text(encoding="utf-8")
        self.assertIn('"Lumitron offline"', store)
        self.assertIn(
            '"Lumitron isn\'t running in the background. Try tray menu -> Restart Lumitron (PC app)."',
            store,
        )
        mgr = (PKG / "lumitron_manager.qml").read_text(encoding="utf-8")
        self.assertIn('"Starting Lumitron…"', mgr)
        self.assertIn('"Panel settings error: "', mgr)
        setup = (PKG / "qml" / "lumitron" / "PanelSetup.qml").read_text(encoding="utf-8")
        self.assertIn("dlg.showPw ? TextInput.Normal : TextInput.Password", setup)
        self.assertIn('"Pair now"', setup)
        self.assertIn('"Full reset to latest firmware…"', setup)
        self.assertIn("req.reinstall = true", setup)


@unittest.skipUnless(HAVE_PYSIDE, "PySide6 not installed (uv sync --extra ui)")
class PySideLoads(unittest.TestCase):
    """Each top-level window loads in the PySide6 engine with no QML warnings or errors."""

    def _check(self, window: str, args: list[str]) -> None:
        r = _run_host([window, *args, "--check-ms", CHECK_MS])
        self.assertEqual(r.returncode, 0, f"{window}: rc={r.returncode}\n{r.stderr[-3000:]}")
        self.assertNotIn("QML:", r.stderr)

    def test_check_mode_fails_on_a_qml_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.qml"
            bad.write_text("import QtQuick\nWindow { visible: true; Component.onCompleted: noSuchThing.go() }\n")
            code = ("import sys; from pathlib import Path; import lumitron_host.ui as ui; "
                    f"ui.WINDOWS['corner'] = (Path('x'), Path({str(bad)!r})); "
                    "from lumitron_host.ui import pyside_host; "
                    "sys.exit(pyside_host.main(['h', 'corner', '--check-ms', '200']))")
            r = _run_host(None, code)
        self.assertEqual(r.returncode, 1, r.stderr[-2000:])
        self.assertIn("noSuchThing", r.stderr)

    def test_manager(self) -> None:
        self._check("manager", ["--api", f"http://127.0.0.1:{_closed_port()}", "--tab", "settings"])

    def test_manager_screen_inspector(self) -> None:
        self._check("manager", ["--api", f"http://127.0.0.1:{_closed_port()}", "--tab", "scenes", "--scene", "screen"])

    def test_corner_hud(self) -> None:
        self._check("corner", ["--port", str(_closed_port())])

    def test_screen_selector(self) -> None:
        self._check("overlay", ["--port", str(_closed_port())])


if __name__ == "__main__":
    unittest.main()
