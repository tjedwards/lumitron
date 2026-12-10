"""DisplayManager: absolute parked level over KDE's normal brightness."""

from __future__ import annotations

import sys
import unittest
from types import SimpleNamespace
from unittest import mock

if not sys.platform.startswith("linux"):
    raise unittest.SkipTest("KDE ScreenBrightness over D-Bus (Linux adapter)")

from dbus_fast import MessageType, Variant  # noqa: E402

from lumitron_host.oslayer.linux import kde  # noqa: E402
from lumitron_host.oslayer.linux.kde import DisplayManager  # noqa: E402


class FakeBus:
    """Answers the ScreenBrightness calls DisplayManager makes and records SetBrightness."""

    connected = True

    def __init__(self, displays: list[str], top: int = 10000):
        self.displays = displays
        self.top = top
        self.set_calls: list[tuple[str, list]] = []

    async def call(self, msg):
        if msg.member == "Get":
            prop = msg.body[1]
            val = Variant("as", self.displays) if prop == "DisplaysDBusNames" else Variant("i", self.top)
            return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[val])
        if msg.member == "SetBrightness":
            self.set_calls.append((msg.path, list(msg.body)))
            return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[])
        return SimpleNamespace(message_type=MessageType.ERROR, body=["unexpected"])


class Harness(unittest.IsolatedAsyncioTestCase):
    def make(self, dim: int, normal: int | None) -> tuple[DisplayManager, list[int]]:
        dm = DisplayManager(dim)
        applied: list[int] = []

        async def outputs() -> list[str]:
            if normal is not None and dm.normal_pct is None:
                dm.normal_pct = normal
            return ["HDMI-A-1"]

        async def spawn(*args, **_kw):
            applied.append(int(args[-1].rsplit(".", 1)[1]))
            proc = mock.Mock()
            proc.wait = mock.AsyncMock(return_value=0)
            return proc

        dm.get_enabled_outputs = outputs  # type: ignore[method-assign]
        patcher = mock.patch.object(kde.asyncio, "create_subprocess_exec", side_effect=spawn)
        patcher.start()
        self.addCleanup(patcher.stop)
        return dm, applied


class Factor(Harness):
    def test_level_is_absolute_over_normal(self):
        dm = DisplayManager(7)
        dm.normal_pct = 70
        self.assertEqual(dm.dimming_factor(), 10)

    def test_level_above_normal_means_no_dim(self):
        dm = DisplayManager(80)
        dm.normal_pct = 40
        self.assertEqual(dm.dimming_factor(), 100)

    def test_unknown_normal_falls_back_to_level(self):
        self.assertEqual(DisplayManager(30).dimming_factor(), 30)

    def test_blackout_is_zero_until_restore(self):
        dm = DisplayManager(30)
        dm.normal_pct = 70
        dm.blacked_out = True
        self.assertEqual(dm.dimming_factor(), 0)

    def test_note_brightness_reads_kscreen_fraction(self):
        dm = DisplayManager(30)
        dm._note_brightness({"brightness": 0.7})
        self.assertEqual(dm.normal_pct, 70)


class Apply(Harness):
    async def test_dim_applies_factor(self):
        dm, applied = self.make(dim=35, normal=70)
        await dm.dim()
        self.assertTrue(dm.is_dimmed)
        self.assertEqual(applied, [50])

    async def test_blackout_then_restore(self):
        dm, applied = self.make(dim=35, normal=70)
        await dm.blackout()
        await dm.restore()
        self.assertEqual(applied, [0, 100])
        self.assertFalse(dm.blacked_out)
        self.assertFalse(dm.is_dimmed)

    async def test_set_brightness_goes_through_powerdevil_and_keeps_level(self):
        dm, applied = self.make(dim=20, normal=80)
        bus = FakeBus(["display2"])
        dm._bus = bus  # type: ignore[assignment]
        await dm.dim()  # 20 / 80 -> 25
        await dm.set_brightness(40)  # same parked level, new factor 20 / 40 -> 50
        self.assertEqual(bus.set_calls, [("/org/kde/ScreenBrightness/display2", [4000, 1])])
        self.assertEqual(dm.normal_pct, 40)
        self.assertEqual(applied, [25, 50])

    async def test_set_brightness_while_blacked_out_keeps_black(self):
        dm, applied = self.make(dim=20, normal=80)
        dm._bus = FakeBus(["display2"])  # type: ignore[assignment]
        await dm.blackout()
        await dm.set_brightness(40)
        self.assertEqual(applied, [0])


if __name__ == "__main__":
    unittest.main()
