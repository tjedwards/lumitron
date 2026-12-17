"""A quick in-and-out of the hot corner must never leave the screen dimmed (daemon park / unpark / popup hold)."""

from __future__ import annotations

import asyncio
import types
import unittest

from lumitron_host.daemon import LGC6Daemon


class FakeDimmer:
    def __init__(self) -> None:
        self.is_dimmed = False
        self.blacked_out = False
        self.normal_pct = 100
        self.dim_percent = 30

    async def dim(self) -> None:
        self.is_dimmed = True

    async def restore(self) -> None:
        self.is_dimmed = False


def bare_daemon() -> LGC6Daemon:
    d = LGC6Daemon.__new__(LGC6Daemon)
    d.cfg = types.SimpleNamespace(corner=types.SimpleNamespace(dim_percent=30))
    d.display_mgr = FakeDimmer()
    d.inhibitor = None
    d.corner_parked = False
    d.parked_since = None
    d.popup_held = False
    d._popup_hold_seq = -1.0
    d._popup_hide_task = None
    d._unpark_pending = False
    d.standby_by_corner = False
    d.panel_off_by_daemon = False
    d.panel_off_reason = None
    d._update_away_timestamp = lambda: None
    d._schedule_popup_hide = lambda delay_s=1.2: None
    return d


class ParkUnparkRace(unittest.IsolatedAsyncioTestCase):
    async def test_unpark_while_the_hud_comes_up_leaves_no_dim(self) -> None:
        d = bare_daemon()

        async def show_popup() -> None:
            await d._on_corner_unpark()  # the pointer left before the HUD was up

        d._show_corner_popup = show_popup
        await d._on_corner_park()
        self.assertFalse(d.corner_parked)
        self.assertFalse(d.display_mgr.is_dimmed)

    async def test_normal_park_dims_and_unpark_restores(self) -> None:
        d = bare_daemon()

        async def show_popup() -> None:
            return None

        d._show_corner_popup = show_popup
        await d._on_corner_park()
        self.assertTrue(d.display_mgr.is_dimmed)
        await d._on_corner_unpark()
        self.assertFalse(d.display_mgr.is_dimmed)


class UnparkOntoTheHud(unittest.IsolatedAsyncioTestCase):
    async def test_unpark_over_the_card_lifts_the_dim_but_keeps_the_hud(self) -> None:
        d = bare_daemon()
        hides: list[float] = []
        d._schedule_popup_hide = lambda delay_s=1.2: hides.append(delay_s)

        async def show_popup() -> None:
            return None

        d._show_corner_popup = show_popup
        await d._on_corner_park()
        d.popup_held = True  # the pointer leaves the corner across the HUD card
        await d._on_corner_unpark()
        self.assertFalse(d.display_mgr.is_dimmed)
        self.assertEqual(hides, [])  # held: the HUD stays open


class PopupHoldOrder(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.d = bare_daemon()
        self.server = await asyncio.start_server(self.d._handle_http_client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self) -> None:
        self.server.close()
        await self.server.wait_closed()

    async def hold(self, query: str) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write(f"GET /popup-hold?{query} HTTP/1.1\r\nHost: x\r\nX-Lumitron: hud\r\n\r\n".encode())
        await writer.drain()
        await reader.read()
        writer.close()
        await asyncio.sleep(0)  # let a restore task scheduled by the release run

    async def test_release_overtaking_its_hold_wins(self) -> None:
        self.d.display_mgr.is_dimmed = True  # dimmed by the park; the pointer is already out of the corner
        await self.hold("hold=0&seq=1001")    # release, sent second, arrives first
        await self.hold("hold=1&seq=1000")    # the stale hold arrives late: ignored
        self.assertFalse(self.d.popup_held)
        self.assertFalse(self.d.display_mgr.is_dimmed)

    async def test_in_order_hold_then_release(self) -> None:
        self.d.display_mgr.is_dimmed = True
        await self.hold("hold=1&seq=5")
        self.assertTrue(self.d.popup_held)
        self.assertTrue(self.d.display_mgr.is_dimmed)
        await self.hold("hold=0&seq=6")
        self.assertFalse(self.d.popup_held)
        self.assertFalse(self.d.display_mgr.is_dimmed)

    async def test_without_seq_still_works(self) -> None:
        await self.hold("hold=1")
        self.assertTrue(self.d.popup_held)
        await self.hold("hold=0&seq=bad")
        self.assertFalse(self.d.popup_held)


class FakeInhibitor:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def inhibit(self) -> None:
        self.calls.append("inhibit")

    async def uninhibit(self) -> None:
        self.calls.append("uninhibit")


class KeepAwakeSwitch(unittest.IsolatedAsyncioTestCase):
    def make(self) -> LGC6Daemon:
        from lumitron_host.config import CornerConfig, PowerConfig, ScreenConfig

        d = bare_daemon()
        d.cfg = types.SimpleNamespace(corner=CornerConfig(), power=PowerConfig(), screen=ScreenConfig(),
                                      save=lambda: d.saved.append(True))
        d.saved = []
        d.inhibitor = FakeInhibitor()
        return d

    async def test_switch_sets_all_three_and_saves(self) -> None:
        d = self.make()
        out = await d._apply_live_config({"keep_awake": ["0"]})
        c = d.cfg.corner
        self.assertEqual((c.inhibit_sleep, c.inhibit_screensaver, c.inhibit_systemd), (False, False, False))
        self.assertFalse(out["keep_awake"])
        self.assertEqual(d.saved, [True])
        self.assertEqual(d.inhibitor.calls, [])  # not parked: applies at the next park
        out = await d._apply_live_config({"keep_awake": ["1"]})
        self.assertTrue(out["keep_awake"] and c.inhibit_sleep and c.inhibit_systemd)
        await d._apply_live_config({"keep_awake": ["1"]})  # unchanged: no save
        self.assertEqual(d.saved, [True, True])

    async def test_flip_while_parked_applies_now(self) -> None:
        d = self.make()
        d.corner_parked = True
        await d._apply_live_config({"keep_awake": ["off"]})
        await d._apply_live_config({"keep_awake": ["on"]})
        self.assertEqual(d.inhibitor.calls, ["uninhibit", "uninhibit", "inhibit"])


if __name__ == "__main__":
    unittest.main()
