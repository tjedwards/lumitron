"""Hot corner: the [corner] position setting, the Windows pointer-polling watcher, the KWin script and HUD."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lumitron_host.config import CORNER_POSITIONS, AppConfig, CornerConfig, corner_position
from lumitron_host.oslayer.windows.hotcorner import Win32HotCorner, in_corner

MON = (1000, 50, 1200, 150)   # a monitor off the origin: left, top, right, bottom


class PositionSetting(unittest.TestCase):
    def test_normalises_and_defaults(self):
        self.assertEqual(corner_position("Top_Right"), "top-right")
        self.assertEqual(corner_position(" bottom right "), "bottom-right")
        for bad in (None, "", "middle", 3):
            self.assertEqual(corner_position(bad), "bottom-left")
        self.assertEqual(CornerConfig().position, "bottom-left")

    def test_round_trips_through_the_toml(self):
        cfg = AppConfig()
        cfg.corner.position = "top-left"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.toml"
            p.write_text(cfg.render_toml(), encoding="utf-8")
            self.assertEqual(AppConfig.load(p).corner.position, "top-left")
            p.write_text("[corner]\nposition = \"nowhere\"\n", encoding="utf-8")
            self.assertEqual(AppConfig.load(p).corner.position, "bottom-left")


class InCorner(unittest.TestCase):
    def test_each_corner_of_an_offset_monitor(self):
        cases = {
            "bottom-left": ((1000, 149), (1004, 146)),
            "bottom-right": ((1199, 149), (1196, 146)),
            "top-left": ((1000, 50), (1004, 54)),
            "top-right": ((1199, 50), (1196, 54)),
        }
        for pos, inside in cases.items():
            for x, y in inside:
                self.assertTrue(in_corner((x, y, MON), pos, 4, 4), (pos, x, y))
            for pos2 in CORNER_POSITIONS:
                if pos2 != pos:
                    self.assertFalse(in_corner((*inside[0], MON), pos2, 4, 4), (pos, pos2))
        self.assertFalse(in_corner((1005, 149, MON), "bottom-left", 4, 4))
        self.assertFalse(in_corner((1000, 145, MON), "bottom-left", 4, 4))


class Watcher(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.sample: tuple | None = (1100, 100, MON)
        self.calls: list[str] = []
        self.hc = Win32HotCorner(sample=lambda: self.sample, notify=self.calls.append, clock=lambda: self.now)
        self.hc._cfg = CornerConfig(park_delay_ms=400, position="bottom-left")

    def at(self, t, sample):
        self.now, self.sample = t, sample
        self.hc.poll()

    def test_parks_after_the_delay_and_unparks_on_leave(self):
        corner = (1001, 148, MON)
        self.at(0.0, corner)
        self.at(0.35, corner)
        self.assertEqual(self.calls, [])
        self.at(0.40, corner)
        self.at(0.9, corner)
        self.assertEqual(self.calls, ["park"])
        self.at(1.0, (1100, 100, MON))
        self.at(1.1, (1100, 100, MON))
        self.assertEqual(self.calls, ["park", "unpark"])

    def test_a_brief_pass_through_does_not_park(self):
        self.at(0.0, (1001, 148, MON))
        self.at(0.2, (1100, 100, MON))
        self.at(0.5, (1001, 148, MON))
        self.at(0.8, (1001, 148, MON))
        self.assertEqual(self.calls, [])
        self.at(0.9, (1001, 148, MON))
        self.assertEqual(self.calls, ["park"])

    def test_secure_desktop_keeps_the_state(self):
        corner = (1001, 148, MON)
        self.at(0.0, corner)
        self.at(0.5, corner)
        self.at(1.0, None)               # locked / UAC: no pointer
        self.at(5.0, None)
        self.assertEqual(self.calls, ["park"])
        self.at(5.1, (1100, 100, MON))
        self.assertEqual(self.calls, ["park", "unpark"])

    def test_sample_errors_are_ignored(self):
        def boom():
            raise OSError("no")
        self.hc._sample = boom
        self.hc.poll()
        self.assertEqual(self.calls, [])

    def test_install_runs_one_thread_and_stop_ends_it(self):
        hc = Win32HotCorner(sample=lambda: None, notify=self.calls.append)
        cfg = CornerConfig()
        hc.install(cfg)
        t = hc._thread
        hc.install(cfg)
        self.assertIs(hc._thread, t)
        hc.stop()
        self.assertFalse(t.is_alive())

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_live_sample(self):
        from lumitron_host.oslayer.windows.hotcorner import pointer_sample

        s = pointer_sample()
        if s is None:
            self.skipTest("no pointer (secure desktop)")
        x, y, (left, top, right, bottom) = s
        self.assertTrue(left <= x < right and top <= y < bottom)


class WindowsLayerCorner(unittest.TestCase):
    def test_capability_and_factory(self):
        from lumitron_host.oslayer.windows import WindowsLayer

        layer = WindowsLayer(window=mock.Mock())
        self.assertTrue(layer.caps.hot_corner)
        self.assertIsInstance(layer.hot_corner(), Win32HotCorner)
        self.assertIs(layer.hot_corner(), layer.hot_corner())


def _kde():
    try:
        from lumitron_host.oslayer.linux import kde
    except ImportError:          # dbus-fast is Linux-only
        return None
    return kde


@unittest.skipIf(_kde() is None, "needs the Linux layer's dependencies")
class KWinScript(unittest.TestCase):
    def render(self, position):
        kde = _kde()

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(kde, "KWIN_SCRIPT_DIR", Path(d)), \
                mock.patch.object(kde.subprocess, "run"):
            kde.install_kwin_corner_script(CornerConfig(position=position), disable_legacy=False)
            return (Path(d) / "contents" / "ui" / "main.qml").read_text(encoding="utf-8")

    def test_position_reaches_the_script(self):
        qml = self.render("bottom-left")
        self.assertIn("property bool cornerTop: false", qml)
        self.assertIn("property bool cornerRight: false", qml)
        qml = self.render("top-right")
        self.assertIn("property bool cornerTop: true", qml)
        self.assertIn("property bool cornerRight: true", qml)


class HudFiles(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1] / "src" / "lumitron_host"

    def test_hud_reads_the_corner_argument(self):
        hud = (self.ROOT / "qml" / "lumitron" / "CornerHud.qml").read_text(encoding="utf-8")
        self.assertIn("parseCornerArg(Qt.application.arguments)", hud)
        plain = (self.ROOT / "qml" / "plain" / "corner_popup.qml").read_text(encoding="utf-8")
        self.assertIn("hud.cornerRight", plain)
        self.assertIn("hud.cornerTop", plain)
        shell = (self.ROOT / "corner_popup.qml").read_text(encoding="utf-8")
        self.assertIn("AnchorTop", shell)


if __name__ == "__main__":
    unittest.main()
