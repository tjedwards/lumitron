"""Corner HUD process handling and the Lumitron launcher install (no display needed)."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lumitron_host.cli import LUMITRON_DESKTOP, PROJECT_ROOT, _install_desktop_entry
from lumitron_host.daemon import LGC6Daemon, _drain_stderr

# Far more than a pipe buffer (64 KiB on Linux): without a reader the child blocks forever.
CHATTY = [sys.executable, "-c", "import sys\nfor _ in range(4000): sys.stderr.write('w' * 99 + '\\n')"]


class StderrDrain(unittest.IsolatedAsyncioTestCase):
    async def test_chatty_child_exits(self) -> None:
        proc = await asyncio.create_subprocess_exec(
            *CHATTY, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        task = asyncio.create_task(_drain_stderr(proc, "test"))
        self.assertEqual(await asyncio.wait_for(proc.wait(), 10), 0)
        await asyncio.wait_for(task, 5)

    async def test_line_over_the_stream_limit(self) -> None:
        # One 300 KB line: readline() would raise past the 64 KiB limit and stop draining.
        argv = [sys.executable, "-c", "import sys; sys.stderr.write('x' * 300000 + '\\n'); "
                "sys.stderr.write('y' * 300000)"]
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        task = asyncio.create_task(_drain_stderr(proc, "test"))
        self.assertEqual(await asyncio.wait_for(proc.wait(), 10), 0)
        await asyncio.wait_for(task, 5)

    async def test_corner_popup_stderr_is_drained(self) -> None:
        real_exec = asyncio.create_subprocess_exec
        launched: list[tuple[str, ...]] = []

        async def fake_exec(*argv: str, **kw: object) -> asyncio.subprocess.Process:
            launched.append(argv)
            return await real_exec(*CHATTY, **kw)  # same pipes the daemon asks for

        d = LGC6Daemon.__new__(LGC6Daemon)  # only the HUD spawn path: no D-Bus, no TV
        d.cfg = SimpleNamespace(corner=SimpleNamespace(show_popup=True))
        d._popup_hide_task = None
        d._popup_proc = None
        d._popup_stderr_task = None
        with mock.patch("lumitron_host.daemon.asyncio.create_subprocess_exec", fake_exec), \
                mock.patch.dict("os.environ", {"LUMITRON_UI_HOST": "qml6"}):
            await d._show_corner_popup()
        self.assertEqual(launched[0][0], "qml6")
        self.assertTrue(launched[0][1].endswith("corner_popup.qml"))
        self.assertIsNotNone(d._popup_proc)
        self.assertEqual(await asyncio.wait_for(d._popup_proc.wait(), 10), 0)
        await asyncio.wait_for(d._popup_stderr_task, 5)


@unittest.skipUnless(sys.platform.startswith("linux"), "XDG .desktop launcher (Linux)")
class Launcher(unittest.TestCase):
    def test_desktop_entry_gets_an_absolute_exec(self) -> None:
        src = PROJECT_ROOT / LUMITRON_DESKTOP
        with tempfile.TemporaryDirectory() as tmp:
            dst = _install_desktop_entry(src, Path(tmp) / "applications", Path("/opt/x/bin/lumitron"))
            self.assertEqual(dst.name, "lumitron.desktop")
            lines = dst.read_text(encoding="utf-8").splitlines()
        self.assertIn("Exec=/opt/x/bin/lumitron lumitron ui", lines)
        self.assertIn("Name=Lumitron", lines)
        self.assertIn("Categories=Utility;", lines)
        self.assertEqual(len(lines), len(src.read_text(encoding="utf-8").splitlines()))


if __name__ == "__main__":
    unittest.main()
