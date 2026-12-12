"""Windows corner dimming / screen brightness (oslayer/windows/dimmer.py), with the Magnification API faked."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

from lumitron_host.oslayer.windows.dimmer import Win32Dimmer, level_for


class FakeEffect:
    def __init__(self) -> None:
        self.levels: list[int] = []
        self.closed = False

    def apply_soon(self, level: int) -> None:
        self.levels.append(level)

    async def apply(self, level: int) -> bool:
        self.levels.append(level)
        return True

    def close(self) -> None:
        self.closed = True


def run(coro):
    return asyncio.run(coro)


class LevelTests(unittest.TestCase):
    def test_levels(self) -> None:
        self.assertEqual(level_for(80, 30, dimmed=False, blacked_out=False), 80)
        self.assertEqual(level_for(80, 30, dimmed=True, blacked_out=False), 30)
        self.assertEqual(level_for(20, 30, dimmed=True, blacked_out=False), 20)  # parked never brighter than normal
        self.assertEqual(level_for(80, 30, dimmed=True, blacked_out=True), 0)


class DimmerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "brightness.json"
        self.fx = FakeEffect()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def make(self, dim: int = 30) -> Win32Dimmer:
        return Win32Dimmer(dim, state_file=self.state, effect=lambda: self.fx)

    def test_park_and_restore(self) -> None:
        d = self.make()
        self.assertEqual(d.normal_pct, 100)
        self.assertEqual(self.fx.levels, [])  # full brightness: nothing applied at start
        run(d.dim())
        self.assertTrue(d.is_dimmed)
        run(d.dim())  # already dimmed: no second write
        run(d.restore())
        self.assertFalse(d.is_dimmed)
        self.assertEqual(self.fx.levels, [30, 100])

    def test_dim_percent_live_while_parked(self) -> None:
        d = self.make()
        run(d.set_dim_percent(50))
        self.assertEqual(self.fx.levels, [])
        run(d.dim())
        run(d.set_dim_percent(10))
        self.assertEqual(self.fx.levels, [50, 10])

    def test_brightness_is_saved_and_reapplied(self) -> None:
        d = self.make()
        run(d.set_brightness(60))
        self.assertEqual(json.loads(self.state.read_text())["normal_brightness"], 60)
        self.assertEqual(self.fx.levels, [60])
        self.fx = FakeEffect()
        d2 = self.make()
        self.assertEqual(d2.normal_pct, 60)
        self.assertEqual(self.fx.levels, [60])  # put back at start
        run(d2.restore())  # not dimmed: no write
        self.assertEqual(self.fx.levels, [60])

    def test_brightness_floor_and_blackout(self) -> None:
        d = self.make()
        run(d.set_brightness(0))
        self.assertEqual(d.normal_pct, 5)
        run(d.blackout())
        run(d.restore())
        self.assertEqual(self.fx.levels, [5, 0, 5])
        self.assertFalse(d.blacked_out)

    def test_bad_state_file(self) -> None:
        self.state.write_text("not json")
        self.assertEqual(self.make().normal_pct, 100)

    def test_close(self) -> None:
        self.make().close()
        self.assertTrue(self.fx.closed)


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class LiveTests(unittest.TestCase):
    def test_layer_factory_and_display_mode(self) -> None:
        from lumitron_host.oslayer.windows import WindowsLayer
        from lumitron_host.oslayer.windows.dimmer import primary_display_mode

        layer = WindowsLayer()
        self.assertTrue(layer.caps.desktop_dim)
        self.assertIsInstance(layer.display_dimmer(30), Win32Dimmer)
        self.assertIs(layer.display_dimmer(30), layer.display_dimmer(30))
        layer._dimmer.close()
        mode = primary_display_mode()
        self.assertIn("resolution", mode)


if __name__ == "__main__":
    unittest.main()
