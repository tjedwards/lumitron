"""Windows audio outputs (oslayer/windows/audio.py): the AudioBackend over a fake Core Audio, plus a live read."""

from __future__ import annotations

import asyncio
import sys
import unittest

from lumitron_host.audio_sinks import merge_sinks_with_config
from lumitron_host.config import AudioConfig
from lumitron_host.oslayer.windows.audio import Win32Audio, device_part, short_label

TV = "{0.0.0.00000000}.{aaaa}"
STEAM = "{0.0.0.00000000}.{bbbb}"
BCAST = "{0.0.0.00000000}.{cccc}"


class FakeCore:
    def __init__(self) -> None:
        self.default = TV
        self.muted = {TV: False, STEAM: False, BCAST: True}
        self.calls: list[tuple] = []

    def list_outputs(self):
        return [
            {"id": TV, "friendly": "LG TV SSCR2 (NVIDIA High Definition Audio)", "desc": "LG TV SSCR2",
             "muted": self.muted[TV]},
            {"id": STEAM, "friendly": "Speakers (Steam Streaming Speakers)", "desc": "Speakers",
             "muted": self.muted[STEAM]},
            {"id": BCAST, "friendly": "Speakers (NVIDIA Broadcast)", "desc": "Speakers", "muted": self.muted[BCAST]},
            {"id": "", "friendly": "broken", "desc": "", "muted": False},
        ]

    def default_id(self):
        return self.default

    def set_default(self, device_id):
        self.calls.append(("default", device_id))
        self.default = device_id

    def set_mute_all(self, muted):
        self.calls.append(("mute", muted))
        for k in self.muted:
            self.muted[k] = muted
        return len(self.muted)


class Win32AudioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.core = FakeCore()
        self.audio = Win32Audio(factory=lambda: self.core)

    def test_list_labels_and_default(self) -> None:
        sinks, default = asyncio.run(self.audio.list_sinks())
        self.assertEqual(default, TV)
        self.assertEqual([s["name"] for s in sinks], [TV, STEAM, BCAST])  # an endpoint without an id is dropped
        self.assertEqual([s["default_label"] for s in sinks], ["LG TV SSCR2", "Steam Streaming Speakers"[:21] + "…",
                                                               "NVIDIA Broadcast"])
        self.assertEqual([s["active"] for s in sinks], [True, False, False])
        self.assertEqual(sinks[2]["muted"], True)
        self.assertEqual(sinks[0]["description"], "LG TV SSCR2 (NVIDIA High Definition Audio)")

    def test_switch_unmutes_and_quick_view(self) -> None:
        asyncio.run(self.audio.set_default_sink(f" {BCAST} "))
        self.assertEqual(self.core.calls, [("default", BCAST), ("mute", False)])
        sinks, default = asyncio.run(self.audio.list_sinks())
        view = merge_sinks_with_config(sinks, default, AudioConfig(quick_sinks=[BCAST, TV, "gone"]))
        self.assertEqual([q["name"] for q in view["quick_sinks"]], [BCAST, TV])
        self.assertFalse(view["default_muted"])

    def test_mute_all_and_bad_name(self) -> None:
        asyncio.run(self.audio.set_all_sinks_mute(True))
        self.assertEqual(self.core.calls, [("mute", True)])
        with self.assertRaises(ValueError):
            asyncio.run(self.audio.set_default_sink("  "))

    def test_com_failure_lists_nothing(self) -> None:
        def boom():
            raise OSError("no COM")

        self.assertEqual(asyncio.run(Win32Audio(factory=boom).list_sinks()), ([], ""))

    def test_label_helpers(self) -> None:
        self.assertEqual(device_part("Speakers (NVIDIA Broadcast)"), "NVIDIA Broadcast")
        self.assertEqual(device_part("Speakers"), "")
        self.assertEqual(short_label("", "Speakers (X)"), "Speakers (X)")
        self.assertEqual(short_label("", ""), "Audio")


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class LiveReadTests(unittest.TestCase):
    def test_lists_real_outputs_read_only(self) -> None:
        sinks, default = asyncio.run(Win32Audio().list_sinks())
        if sinks:  # a CI box may have no audio device
            self.assertIn(default, {s["name"] for s in sinks})
            self.assertTrue(all(s["default_label"] for s in sinks))


if __name__ == "__main__":
    unittest.main()
