"""Screen mirror: the portable MirrorCore and the Windows worker (fake GDI grabs, real localhost UDP), plus the
daemon-side worker launch and scope. numpy is a Windows-only dependency, so the worker tests skip without it."""

from __future__ import annotations

import socket
import sys
import unittest
from unittest import mock

try:
    import numpy as np
except ImportError:  # Linux venv: the Linux worker runs under the system python3
    np = None

needs_numpy = unittest.skipIf(np is None, "numpy (Windows dependency)")


def _free_udp_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@needs_numpy
class WinWorkerTests(unittest.TestCase):
    def setUp(self):
        from lumitron_host import screen_worker as sw
        from lumitron_host.oslayer.windows import screen_worker as wsw

        self.sw, self.wsw = sw, wsw
        self.events: list[tuple[str, dict]] = []
        patcher = mock.patch.object(sw, "emit", lambda ev, **kw: self.events.append((ev, kw)))
        patcher.start()
        self.addCleanup(patcher.stop)

        # a 200x100 "monitor": every pixel encodes its position (R = x, G = y, B = 7)
        ys, xs = np.mgrid[0:100, 0:200]
        self.desktop = np.zeros((100, 200, 4), dtype=np.uint8)
        self.desktop[..., 2] = xs          # BGRA: R
        self.desktop[..., 1] = ys          # G
        self.desktop[..., 0] = 7           # B
        self.grabs: list[tuple[int, int, int, int]] = []
        self.closed = 0

        def grab(left, top, w, h):
            self.grabs.append((left, top, w, h))
            return self.desktop[top - 50:top - 50 + h, left - 1000:left - 1000 + w].tobytes()

        def opener():
            sct = mock.Mock()
            sct.close.side_effect = lambda: setattr(self, "closed", self.closed + 1)
            return sct, (1000, 50, 200, 100), grab   # the primary monitor need not sit at 0,0 here

        self.port = _free_udp_port()
        self.panel = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.panel.bind(("127.0.0.1", self.port))
        self.panel.settimeout(2.0)
        self.addCleanup(self.panel.close)
        self.w = wsw.WinScreenWorker(self.port, "auto", 30, True, neighbour_ips=lambda: [], opener=opener)
        self.addCleanup(self.w.sock.close)

    def announce(self, cols=4, rows=2, boot=7):
        self.panel.sendto(b"BPONG S %d %d %d\n" % (cols, rows, boot), ("127.0.0.1", self.w.sock.getsockname()[1]))
        import time

        deadline = time.monotonic() + 2.0
        while "127.0.0.1" not in self.w.peers and time.monotonic() < deadline:
            self.w._on_udp()

    def recv_frame(self, cols=4):
        """Reassemble one full frame (FLAG_FULL bands until FLAG_END) -> (rows, cols, 3)."""
        rows: dict[int, bytes] = {}
        while True:
            data, _ = self.panel.recvfrom(2048)
            if data.startswith(b"BPING"):
                continue
            tag, _seq, flags, y0, n = data[:5]
            self.assertEqual(tag, 70)
            for i in range(n):
                rows[y0 + i] = data[5 + i * cols * 3:5 + (i + 1) * cols * 3]
            if flags & self.sw.FLAG_END:
                return np.frombuffer(b"".join(rows[k] for k in sorted(rows)), dtype=np.uint8).reshape(len(rows), cols, 3)

    def cmd(self, **msg):
        self.w._handle(msg)

    def test_capture_reports_the_primary_monitor_frame_first(self):
        self.cmd(cmd="capture_start")
        caps = [kw for ev, kw in self.events if ev == "capture"]
        self.assertEqual(caps[0], {"state": "frame", "width": 200, "height": 100, "format": "BGRA"})
        self.assertEqual(caps[1]["state"], "started")
        self.assertEqual(caps[1]["size"], [200, 100])
        self.cmd(cmd="capture_stop")
        self.assertEqual(self.closed, 1)
        self.assertEqual(self.events[-1], ("capture", {"state": "stopped"}))

    def test_preview_grabs_only_the_box_and_sends_exact_pixels(self):
        self.cmd(cmd="capture_start")
        self.announce()
        self.cmd(cmd="rect", x=10, y=20, w=4, h=2, sw=200, sh=100, lw=200, lh=100)
        self.cmd(cmd="mode", mode="preview")
        self.w._tick()
        self.assertEqual(self.grabs, [(1000 + 8, 50 + 18, 8, 6)])     # the box plus a 2 px margin
        img = self.recv_frame()
        self.assertEqual(img[:, :, 0].tolist(), [[10, 11, 12, 13]] * 2)  # R = x (1:1 is exact)
        self.assertEqual(img[:, 0, 1].tolist(), [20, 21])                # G = y
        gen = self.w.frame_gen
        self.w._tick()                                                     # same pixels: not a new frame
        self.assertEqual(self.w.frame_gen, gen)
        self.desktop[20, 10, 2] = 99
        self.w._tick()
        self.assertEqual(self.w.frame_gen, gen + 1)

    def test_idle_does_not_grab_and_box_is_clamped_to_the_monitor(self):
        self.cmd(cmd="capture_start")
        self.announce()
        self.cmd(cmd="rect", x=198, y=99, w=4, h=2, sw=200, sh=100, lw=200, lh=100)
        self.w._tick()
        self.assertEqual(self.grabs, [])                                   # mode idle
        self.cmd(cmd="mode", mode="preview")
        self.w._tick()
        left, top, w, h = self.grabs[-1]
        self.assertEqual((left, top), (1000 + 196, 50 + 97))
        self.assertLessEqual(left + w, 1200)
        self.assertLessEqual(top + h, 150)
        img = self.recv_frame()
        self.assertEqual(img[1, 3].tolist(), [0, 0, 0])                    # off-screen is black

    def test_pixel_art_modes_grab_the_grid_window_too(self):
        self.cmd(cmd="capture_start")
        self.announce()
        self.cmd(cmd="sampler", name="pixel")
        self.cmd(cmd="rect", x=90, y=40, w=8, h=4, sw=200, sh=100, lw=200, lh=100)
        self.cmd(cmd="mode", mode="preview")
        self.w._tick()
        self.assertEqual(self.grabs[-1], (1000, 50, 200, 100))            # grid window covers the small monitor

    def test_still_freezes_the_current_screen(self):
        self.cmd(cmd="capture_start")
        self.announce()
        self.cmd(cmd="rect", x=0, y=0, w=4, h=2, sw=200, sh=100, lw=200, lh=100)
        self.desktop[0, 0, 2] = 200
        self.cmd(cmd="mode", mode="still")
        self.assertEqual(self.recv_frame()[0, 0, 0], 200)
        self.assertIn(("still_sent", {"crop": (0, 0, 4, 2)}), self.events)

    def test_scope_limits_probes_and_drops_other_panels(self):
        sent = []
        self.w._neighbour_ips = lambda: ["192.168.1.85", "192.168.1.136"]
        self.w.sock = mock.Mock(wraps=self.w.sock)
        self.w.sock.sendto.side_effect = lambda data, addr: sent.append((data, addr[0]))
        self.cmd(cmd="capture_start")
        self.w.peers["192.168.1.85"] = self.sw.Peer("192.168.1.85", 21, 31, 1)
        self.cmd(cmd="scope", hosts=["192.168.1.136"])
        self.assertNotIn("192.168.1.85", self.w.peers)
        self.assertEqual(self.events[-1][0], "peers")
        probed = {ip for data, ip in sent if data.startswith(b"BPING")}
        self.assertEqual(probed, {"192.168.1.136", "127.0.0.1"})
        self.assertIsNone(self.w._sweep_step)                              # never sweeps the /24 while scoped
        self.assertFalse(self.w._allowed("192.168.1.85"))
        self.assertTrue(self.w._allowed("127.0.0.1"))
        self.cmd(cmd="scope", hosts=None)
        self.assertTrue(self.w._allowed("192.168.1.85"))

    def test_loop_step_runs_commands_and_quits_on_eof(self):
        self.w.commands.put(b'{"cmd": "sampler", "name": "sharp"}\n')
        self.w.commands.put(b"not json\n")
        self.w.step(0.0, 1e9, 1e9)
        self.assertEqual(self.w.sampler, "sharp")
        self.assertTrue(any(ev == "log" and "command error" in kw["msg"] for ev, kw in self.events))
        self.w.commands.put(None)
        self.w.step(0.0, 1e9, 1e9)
        self.assertFalse(self.w._running)


@needs_numpy
class SamplerTests(unittest.TestCase):
    def test_linear_average_and_contrast(self):
        from lumitron_host import screen_worker as sw

        region = np.zeros((2, 4, 3), dtype=np.uint8)
        region[:, :2] = 255
        out = sw.sample_region(region, 2, 1, "linear")
        self.assertEqual(out.shape, (1, 2, 3))
        self.assertEqual(out[0, 0].tolist(), [255, 255, 255])
        self.assertEqual(out[0, 1].tolist(), [0, 0, 0])
        self.assertLess(sw.apply_contrast(np.full((1, 1, 3), 64, np.uint8), 8)[0, 0, 0], 64)   # darks go darker
        self.assertGreater(sw.apply_contrast(np.full((1, 1, 3), 64, np.uint8), -8)[0, 0, 0], 64)


class MirrorLaunchTests(unittest.IsolatedAsyncioTestCase):
    def make(self):
        from lumitron_host.config import ScreenConfig
        from lumitron_host.screen import ScreenMirror

        return ScreenMirror(ScreenConfig())

    def test_worker_argv_per_platform(self):
        from lumitron_host import screen

        with mock.patch.object(screen.sys, "platform", "win32"):
            self.assertEqual(screen.ScreenMirror._worker_argv("python3"),
                             [sys.executable, "-m", "lumitron_host.oslayer.windows.screen_worker"])
            with mock.patch.object(screen.sys, "frozen", True, create=True):
                self.assertEqual(screen.ScreenMirror._worker_argv("python3"), [sys.executable, "--screen-worker"])
        with mock.patch.object(screen.sys, "platform", "linux"):
            self.assertEqual(screen.ScreenMirror._worker_argv("python3"), ["python3", str(screen.WORKER_PATH)])

    async def test_scope_is_sent_only_when_it_changes(self):
        m = self.make()
        sent = []

        async def send(msg):
            sent.append(msg)

        m._send = send
        await m._push_scope()                       # no scope callable: LAN discovery, already the default
        self.assertEqual(sent, [])
        host = ["192.168.1.136"]
        m.scope = lambda: set(host)
        await m._push_scope()
        await m._push_scope()
        host[:] = []
        await m._push_scope()
        m.scope = lambda: 1 / 0                     # a failing scope sends nowhere
        await m._push_scope()
        m.scope = lambda: None
        await m._push_scope()
        self.assertEqual(sent, [{"cmd": "scope", "hosts": ["192.168.1.136"]}, {"cmd": "scope", "hosts": []},
                                {"cmd": "scope", "hosts": None}])

    async def test_kwin_steps_are_skipped_off_linux(self):
        from lumitron_host import screen

        m = self.make()
        m.cfg.undim_while_selecting = True
        with mock.patch.object(screen.sys, "platform", "win32"), \
                mock.patch.object(screen.ScreenMirror, "_kwin", side_effect=AssertionError("qdbus6 called")):
            await m._ensure_capture_exclusion()
            await m._suspend_dim()
        self.assertFalse(m._dim_suspended)


if __name__ == "__main__":
    unittest.main()
