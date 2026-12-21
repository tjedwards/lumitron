"""Unit tests for the audio-link analyzer, packet format, OS-layer capture, config, and wiring."""

from __future__ import annotations

import array
import asyncio
import ctypes
import importlib.util
import io
import json
import math
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lumitron_host import oslayer
from lumitron_host.audio_link import (
    AUDIO_LINK_PORT,
    MAX_PACKET_BYTES,
    SAMPLE_RATE,
    WINDOW_SIZE,
    ZERO_FRAME,
    AudioAnalyzer,
    AudioFrame,
    AudioLinkSender,
    format_packet,
)
from lumitron_host.config import AppConfig, AudioLinkConfig
from lumitron_host.lumitron import AUDIO_SCENES, Inputs, LumitronController
from lumitron_host.oslayer.base import AudioCapture
from lumitron_host.oslayer.linux.audio_capture import (
    DEFAULT_MONITOR,
    DEFAULT_STREAM_NAME,
    LinuxAudioCapture,
    build_parec_cmd,
    build_pw_record_cmd,
    s16le_to_float_array,
    select_linux_capture_cmd,
)
from lumitron_host.oslayer.null import NullAudioCapture, NullLayer
from lumitron_host.oslayer.windows.audio_capture import (
    GUID,
    WAVE_FORMAT_EXTENSIBLE,
    WAVE_FORMAT_IEEE_FLOAT,
    WAVE_FORMAT_PCM,
    WAVEFORMATEX,
    WAVEFORMATEXTENSIBLE,
    WindowsAudioCapture,
    decode_mix_format,
    mix_bytes_to_mono_resample,
)

HAS_WEBSOCKETS = importlib.util.find_spec("websockets") is not None


def _sine(freq_hz: float, n: int = WINDOW_SIZE, rate: int = SAMPLE_RATE, amp: float = 0.5) -> array.array[float]:
    step = 2.0 * math.pi * freq_hz / float(rate)
    return array.array("f", (amp * math.sin(step * i) for i in range(n)))


class FormatPacketTests(unittest.TestCase):
    def test_standard_packet_and_length(self) -> None:
        pkt = format_packet(AudioFrame(level=180, flux=42, bands=(210, 190, 140, 95, 70, 45, 25, 10)))
        self.assertEqual(pkt, b"A 1 180 42 210 190 140 95 70 45 25 10\n")
        self.assertLessEqual(len(pkt), MAX_PACKET_BYTES)
        self.assertEqual(len(pkt.decode("ascii").strip().split()), 12)

    def test_max_values_fit_in_64_bytes(self) -> None:
        pkt = format_packet(AudioFrame(level=255, flux=255, bands=(255,) * 8))
        self.assertLessEqual(len(pkt), MAX_PACKET_BYTES)
        self.assertEqual(pkt, b"A 1 255 255 255 255 255 255 255 255 255 255\n")

    def test_clamping_and_bad_values(self) -> None:
        pkt = format_packet(
            AudioFrame(
                level=999,
                flux=-10,
                bands=(-5, 300, float("nan"), float("inf"), 1, 2, 3),  # type: ignore[arg-type]
            )
        )
        self.assertEqual(pkt, b"A 1 255 0 0 255 0 0 1 2 3 0\n")


class AudioAnalyzerTests(unittest.TestCase):
    def test_sine_80hz_lights_b0_not_b7(self) -> None:
        an = AudioAnalyzer(use_numpy=False)
        sig = _sine(80.0, amp=0.5)
        frame = an.analyze(sig)
        self.assertGreater(frame.level, 100)
        self.assertGreater(frame.bands[0], 180)
        self.assertEqual(frame.bands[7], 0)

    def test_sine_5khz_lights_b7_not_b0(self) -> None:
        an = AudioAnalyzer(use_numpy=False)
        sig = _sine(5000.0, amp=0.5)
        frame = an.analyze(sig)
        self.assertGreater(frame.level, 100)
        self.assertGreater(frame.bands[7], 180)
        self.assertEqual(frame.bands[0], 0)

    def test_silence_returns_zeros(self) -> None:
        an = AudioAnalyzer(use_numpy=False)
        zeros = array.array("f", [0.0]) * WINDOW_SIZE
        # Prime with sound first, then drop to silence
        self.assertGreater(an.analyze(_sine(440.0, amp=0.5)).level, 0)
        silent = an.analyze(zeros)
        self.assertEqual(silent, ZERO_FRAME)

    def test_onset_produces_flux_spike(self) -> None:
        an = AudioAnalyzer(use_numpy=False)
        zeros = array.array("f", [0.0]) * WINDOW_SIZE
        self.assertEqual(an.analyze(zeros).flux, 0)

        # Sharp broadband burst right after silence -> large positive spectral flux
        burst = array.array(
            "f",
            (
                0.25 * math.sin(2.0 * math.pi * 100.0 * i / SAMPLE_RATE)
                + 0.25 * math.sin(2.0 * math.pi * 800.0 * i / SAMPLE_RATE)
                + 0.25 * math.sin(2.0 * math.pi * 3200.0 * i / SAMPLE_RATE)
                for i in range(WINDOW_SIZE)
            ),
        )
        onset = an.analyze(burst)
        self.assertGreater(onset.flux, 180)

        # Repeating the exact same steady signal drops flux near zero
        steady = an.analyze(burst)
        self.assertLess(steady.flux, onset.flux // 4)

    def test_agc_normalizes_quiet_and_loud_copies(self) -> None:
        def chord(amp: float) -> array.array[float]:
            return array.array(
                "f",
                (
                    amp
                    * (
                        0.5 * math.sin(2.0 * math.pi * 90.0 * i / SAMPLE_RATE)
                        + 0.3 * math.sin(2.0 * math.pi * 700.0 * i / SAMPLE_RATE)
                        + 0.2 * math.sin(2.0 * math.pi * 5200.0 * i / SAMPLE_RATE)
                    )
                    for i in range(WINDOW_SIZE)
                ),
            )

        quiet_an = AudioAnalyzer(use_numpy=False)
        loud_an = AudioAnalyzer(use_numpy=False)
        q_frame = quiet_an.analyze(chord(0.05))
        l_frame = loud_an.analyze(chord(0.80))
        self.assertGreater(q_frame.bands[0], 150)
        self.assertGreater(q_frame.bands[3], 150)
        self.assertGreater(q_frame.bands[7], 150)
        for idx in (0, 3, 7):
            self.assertLessEqual(abs(q_frame.bands[idx] - l_frame.bands[idx]), 20)

    def test_cpu_cost_one_second_under_budget(self) -> None:
        an = AudioAnalyzer(use_numpy=False)
        # 1 s of 16 kHz audio at 30 Hz => 30 analysis windows of 512 samples
        one_sec = _sine(220.0, n=SAMPLE_RATE, amp=0.4)
        hop = SAMPLE_RATE // 30
        t0 = time.process_time()
        for i in range(30):
            start = min(i * hop, SAMPLE_RATE - WINDOW_SIZE)
            an.analyze(one_sec[start : start + WINDOW_SIZE])
        elapsed = time.process_time() - t0
        self.assertLess(elapsed, 0.25, f"pure-Python analysis took {elapsed:.3f}s CPU for 1 s of audio")


class LinuxCaptureTests(unittest.TestCase):
    def test_command_construction(self) -> None:
        parec_cmd = build_parec_cmd("/usr/bin/parec")
        self.assertEqual(parec_cmd[0], "/usr/bin/parec")
        self.assertIn("--raw", parec_cmd)
        self.assertIn("--format=s16le", parec_cmd)
        self.assertIn("--rate=16000", parec_cmd)
        self.assertIn("--channels=1", parec_cmd)
        self.assertIn(f"--device={DEFAULT_MONITOR}", parec_cmd)
        self.assertIn(f"--client-name={DEFAULT_STREAM_NAME}", parec_cmd)
        self.assertIn(f"--stream-name={DEFAULT_STREAM_NAME}", parec_cmd)

        pw_cmd = build_pw_record_cmd("/usr/bin/pw-record")
        self.assertEqual(pw_cmd[0], "/usr/bin/pw-record")
        self.assertEqual(pw_cmd[-1], "-")
        self.assertIn("s16", pw_cmd)
        self.assertIn("16000", pw_cmd)
        props_idx = pw_cmd.index("-P") + 1
        props = json.loads(pw_cmd[props_idx])
        self.assertTrue(props["stream.capture.sink"])
        self.assertEqual(props["application.name"], DEFAULT_STREAM_NAME)

    def test_fallback_order_parec_then_pw_record_then_none(self) -> None:
        both = select_linux_capture_cmd(which=lambda n: f"/bin/{n}")
        assert both is not None
        self.assertEqual(both[0], "parec")

        pw_only = select_linux_capture_cmd(which=lambda n: "/bin/pw-record" if n == "pw-record" else None)
        assert pw_only is not None
        self.assertEqual(pw_only[0], "pw-record")

        none_found = select_linux_capture_cmd(which=lambda _n: None)
        self.assertIsNone(none_found)

        cap_missing = LinuxAudioCapture(which=lambda _n: None)
        self.assertFalse(cap_missing.supported)
        with self.assertRaises(RuntimeError):
            cap_missing.start()

    def test_launch_fallback_and_read_stop(self) -> None:
        pcm = struct.pack("<4h", 0, 16384, -16384, 32767)
        samples = s16le_to_float_array(pcm)
        self.assertAlmostEqual(samples[0], 0.0, places=5)
        self.assertAlmostEqual(samples[1], 0.5, places=4)
        self.assertAlmostEqual(samples[2], -0.5, places=4)
        self.assertGreater(samples[3], 0.99)

        calls: list[list[str]] = []

        class FakeProc:
            def __init__(self) -> None:
                self.stdout = io.BytesIO(pcm)
                self.terminated = False
                self.waited = False

            def poll(self):
                return 0 if self.terminated else None

            def terminate(self):
                self.terminated = True

            def kill(self):
                self.terminated = True

            def wait(self, timeout=None):
                self.waited = True
                return 0

        fake_proc = FakeProc()

        def fake_popen(cmd, **_kwargs):
            calls.append(cmd)
            if cmd[0] == "/bin/parec":
                raise OSError("parec broken")
            return fake_proc

        cap = LinuxAudioCapture(which=lambda n: f"/bin/{n}", popen=fake_popen)
        self.assertTrue(cap.supported)
        cap.start()
        self.assertEqual(cap.backend, "pw-record")
        self.assertEqual(len(calls), 2)

        chunk = cap.read(4)
        assert chunk is not None
        self.assertEqual(len(chunk), 4)
        self.assertIsNone(cap.read(4))  # EOF

        cap.stop()
        cap.stop()  # idempotent
        self.assertTrue(fake_proc.terminated)
        self.assertTrue(fake_proc.waited)

    def test_early_exit_parec_falls_through_to_pw_record(self) -> None:
        now = 10.0
        pcm = struct.pack("<4h", 0, 16384, -16384, 32767)
        launched: list[str] = []

        class EarlyExitProc:
            def __init__(self) -> None:
                self.stdout = io.BytesIO(b"")

            def poll(self):
                return 1  # exited immediately (e.g. no PulseAudio server)

            def terminate(self):
                pass

            def kill(self):
                pass

            def wait(self, timeout=None):
                return 1

        class HealthyProc:
            def __init__(self) -> None:
                self.stdout = io.BytesIO(pcm)
                self.terminated = False

            def poll(self):
                return 0 if self.terminated else None

            def terminate(self):
                self.terminated = True

            def kill(self):
                self.terminated = True

            def wait(self, timeout=None):
                return 0

        def fake_popen(cmd, **_kwargs):
            launched.append(cmd[0])
            if cmd[0] == "/bin/parec":
                return EarlyExitProc()
            return HealthyProc()

        cap = LinuxAudioCapture(
            which=lambda n: f"/bin/{n}",
            popen=fake_popen,
            clock=lambda: now,
        )
        # First start picks parec, which exits immediately on its first read.
        cap.start()
        self.assertEqual(cap.backend, "parec")
        now += 0.1
        self.assertIsNone(cap.read(4))
        cap.stop()

        # Next start skips the dead parec and selects pw-record.
        cap.start()
        self.assertEqual(cap.backend, "pw-record")
        chunk = cap.read(4)
        assert chunk is not None
        self.assertEqual(len(chunk), 4)
        cap.stop()

        # Healthy pw-record stopped normally stays preferred over the dead parec.
        cap.start()
        self.assertEqual(cap.backend, "pw-record")
        cap.stop()
        self.assertEqual(launched, ["/bin/parec", "/bin/pw-record", "/bin/pw-record"])

        # If pw-record also exits early, failed set clears and both are retried next time.
        class BothDeadProc(EarlyExitProc):
            pass

        cap2 = LinuxAudioCapture(
            which=lambda n: f"/bin/{n}",
            popen=lambda cmd, **_kw: (launched.append(f"b:{cmd[0]}"), BothDeadProc())[1],
            clock=lambda: now,
        )
        cap2.start()
        self.assertIsNone(cap2.read(4))
        cap2.stop()
        cap2.start()
        self.assertEqual(cap2.backend, "pw-record")
        self.assertIsNone(cap2.read(4))
        cap2.stop()
        cap2.start()
        self.assertEqual(cap2.backend, "parec")
        cap2.stop()


class WindowsCaptureHelperTests(unittest.TestCase):
    def test_decode_mix_formats(self) -> None:
        wfx_f = WAVEFORMATEX(
            wFormatTag=WAVE_FORMAT_IEEE_FLOAT,
            nChannels=2,
            nSamplesPerSec=48000,
            nAvgBytesPerSec=48000 * 8,
            nBlockAlign=8,
            wBitsPerSample=32,
            cbSize=0,
        )
        self.assertEqual(decode_mix_format(bytes(wfx_f)), (48000, 2, 32, True))

        wfx_pcm = WAVEFORMATEX(
            wFormatTag=WAVE_FORMAT_PCM,
            nChannels=2,
            nSamplesPerSec=44100,
            nAvgBytesPerSec=44100 * 4,
            nBlockAlign=4,
            wBitsPerSample=16,
            cbSize=0,
        )
        self.assertEqual(decode_mix_format(bytes(wfx_pcm)), (44100, 2, 16, False))

        ext = WAVEFORMATEXTENSIBLE(
            Format=WAVEFORMATEX(
                wFormatTag=WAVE_FORMAT_EXTENSIBLE,
                nChannels=2,
                nSamplesPerSec=48000,
                nAvgBytesPerSec=48000 * 8,
                nBlockAlign=8,
                wBitsPerSample=32,
                cbSize=ctypes.sizeof(WAVEFORMATEXTENSIBLE) - ctypes.sizeof(WAVEFORMATEX),
            ),
            wValidBitsPerSample=32,
            dwChannelMask=3,
            SubFormat=GUID.of("00000003-0000-0010-8000-00AA00389B71"),
        )
        self.assertEqual(decode_mix_format(bytes(ext)), (48000, 2, 32, True))

    def test_windows_capture_follows_default_device_change(self) -> None:
        now = [10.0]
        cap = WindowsAudioCapture(device_check_s=1.0, clock=lambda: now[0])
        cap._dev_id, cap._next_device_check = "{speakers}", 11.0
        default = ["{speakers}"]
        cap._default_endpoint_id = lambda: default[0]  # type: ignore[method-assign]
        self.assertFalse(cap._default_device_changed())  # rate-limited: not due yet
        now[0] = 11.0
        self.assertFalse(cap._default_device_changed())  # same device
        default[0] = "{headset}"
        now[0] = 11.5
        self.assertFalse(cap._default_device_changed())  # next check not due until 12.0
        now[0] = 12.0
        self.assertTrue(cap._default_device_changed())
        default[0], now[0] = None, 13.0
        self.assertFalse(cap._default_device_changed())  # no output device at all: keep the stream
        cap._capture = object()  # type: ignore[assignment]
        default[0], now[0] = "{headset}", 14.0
        self.assertIsNone(cap.read())  # a change ends the stream so the sender reopens it

    def test_mix_conversion_and_resample(self) -> None:
        # 48 kHz float32 stereo -> 16 kHz mono (3:1 downsample)
        raw_f32 = struct.pack("<12f", 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, -0.5, 0.5, -0.5, 0.5, -0.5, 0.5)
        out, phase = mix_bytes_to_mono_resample(raw_f32, 6, 2, 32, True, 48000, 16000)
        self.assertEqual(len(out), 2)
        self.assertAlmostEqual(out[0], 0.5, places=4)
        self.assertAlmostEqual(out[1], 0.0, places=4)
        self.assertAlmostEqual(phase, 0.0, places=5)

        # int16 stereo 16 kHz -> mono 16 kHz
        raw_i16 = struct.pack("<4h", 16384, 16384, -16384, 0)
        out2, _ = mix_bytes_to_mono_resample(raw_i16, 2, 2, 16, False, 16000, 16000)
        self.assertEqual(len(out2), 2)
        self.assertAlmostEqual(out2[0], 0.5, places=3)
        self.assertAlmostEqual(out2[1], -0.25, places=3)

        # silent flag emits zeros without parsing data
        out3, _ = mix_bytes_to_mono_resample(b"", 6, 2, 32, True, 48000, 16000, silent=True)
        self.assertEqual(list(out3), [0.0, 0.0])


class _FakeCapture(AudioCapture):
    supported = True

    def __init__(self, chunks: list[array.array[float]] | None = None) -> None:
        self.sample_rate = SAMPLE_RATE
        self.starts = 0
        self.stops = 0
        self._chunks = list(chunks or [])
        self._evt = threading.Event()
        self._closed = False

    def start(self) -> None:
        self._closed = False
        self._evt.clear()
        self.starts += 1

    def read(self, nframes: int = WINDOW_SIZE):
        if self._closed:
            return None
        if self._chunks:
            return self._chunks.pop(0)
        self._evt.wait(0.02)
        return array.array("f")

    def stop(self) -> None:
        self._closed = True
        self._evt.set()
        self.stops += 1


class _FakeSock:
    def __init__(self) -> None:
        self.sent: list[tuple[bytes, tuple[str, int]]] = []
        self.closed = False

    def sendto(self, data: bytes, addr: tuple[str, int]) -> int:
        self.sent.append((data, addr))
        return len(data)

    def close(self) -> None:
        self.closed = True


class AudioLinkSenderTests(unittest.IsolatedAsyncioTestCase):
    async def test_silence_timeout_keepalive_and_wake(self) -> None:
        now = 0.0
        sock = _FakeSock()
        cap = _FakeCapture()
        sender = AudioLinkSender(
            cap,
            hz=30,
            port=AUDIO_LINK_PORT,
            socket_factory=lambda: sock,
            clock=lambda: now,
        )
        sender.enabled = True
        sender.host = "127.0.0.1"
        sender._open_socket()

        loud = AudioFrame(level=180, flux=50, bands=(200, 180, 100, 50, 20, 10, 0, 0))
        # Sound sends at full rate (30 Hz => ~33 ms interval)
        self.assertTrue(sender._maybe_send_frame(loud, now))
        self.assertFalse(sender._maybe_send_frame(loud, now + 0.010))
        now = 0.040
        self.assertTrue(sender._maybe_send_frame(loud, now))
        self.assertEqual(sock.sent[0][0], format_packet(loud))
        self.assertEqual(sock.sent[0][1], ("127.0.0.1", AUDIO_LINK_PORT))

        # Silence for < 2.0 s still sends at full rate with zeros
        now = 1.0
        self.assertTrue(sender._maybe_send_frame(ZERO_FRAME, now))
        self.assertEqual(sock.sent[-1][0], format_packet(ZERO_FRAME))
        self.assertFalse(sender.silent)
        now = 1.040
        self.assertTrue(sender._maybe_send_frame(ZERO_FRAME, now))

        # After >= 2.0 s silence (last sound at 0.040 -> silent at 2.050), drops to 2 Hz (0.5 s) zero keepalives
        now = 2.10
        self.assertTrue(sender._maybe_send_frame(ZERO_FRAME, now))
        self.assertTrue(sender.silent)
        self.assertFalse(sender._maybe_send_frame(ZERO_FRAME, 2.30))
        self.assertFalse(sender._maybe_send_frame(ZERO_FRAME, 2.55))
        self.assertTrue(sender._maybe_send_frame(ZERO_FRAME, 2.61))
        self.assertEqual(sock.sent[-1][0], format_packet(ZERO_FRAME))

        # Sound returning wakes immediately without waiting for the rest of the 0.5 s keepalive interval
        self.assertTrue(sender._maybe_send_frame(loud, 2.65))
        self.assertFalse(sender.silent)
        self.assertEqual(sock.sent[-1][0], format_packet(loud))

        await sender.stop()
        self.assertTrue(sock.closed)

    async def test_empty_polls_between_packets_are_not_silence(self) -> None:
        # Like WASAPI: a 10 ms packet, then an empty poll, while sound plays; then nothing at all.
        now = [100.0]
        sig = _sine(440.0, n=160 * 100)
        sock = _FakeSock()

        class PacketCapture(AudioCapture):
            supported = True
            sample_rate = SAMPLE_RATE

            def __init__(self) -> None:
                self.reads = 0
                self.done = threading.Event()

            def start(self) -> None:
                pass

            def read(self, nframes: int = WINDOW_SIZE):
                now[0] += 0.005
                i, self.reads = self.reads, self.reads + 1
                if i >= 240:  # 1 s of sound, then 0.2 s of silence
                    self.done.set()
                    time.sleep(0.002)
                    return array.array("f")
                if i >= 200 or i % 2:
                    return array.array("f")
                k = (i // 2) * 160
                return sig[k : k + 160]

            def stop(self) -> None:
                pass

        cap = PacketCapture()
        sender = AudioLinkSender(cap, hz=30, socket_factory=lambda: sock, clock=lambda: now[0])
        await sender.start("127.0.0.1")
        self.assertTrue(await asyncio.to_thread(cap.done.wait, 5.0))
        await sender.stop()
        zero = format_packet(ZERO_FRAME)
        packets = [entry[0] for entry in sock.sent]
        first = next(i for i, p in enumerate(packets) if p != zero)
        last = max(i for i, p in enumerate(packets) if p != zero)
        self.assertGreaterEqual(last - first, 20)
        self.assertNotIn(zero, packets[first : last + 1])
        self.assertIn(zero, packets[last + 1 :])  # real silence still zeroes the panel

    def test_send_rate_holds_hz_with_frames_slightly_faster(self) -> None:
        # 512-sample windows at 16 kHz arrive every 32 ms (~31 Hz): a 30 Hz stream must keep ~30 packets/s,
        # not drop every other frame that lands a hair before its slot (that gave ~21 Hz on real hardware).
        sock = _FakeSock()
        sender = AudioLinkSender(_FakeCapture(), hz=30, socket_factory=lambda: sock)
        sender.enabled, sender.host = True, "127.0.0.1"
        sender._open_socket()
        loud = AudioFrame(level=200, flux=10, bands=(100,) * 8)
        t, sent = 50.0, 0
        for _ in range(int(5.0 / 0.032)):
            sent += sender._maybe_send_frame(loud, t)
            t += 0.032
        self.assertGreaterEqual(sent, 5 * 30 - 3)
        self.assertLessEqual(sent, 5 * 30 + 1)
        # After a long gap the grid restarts instead of bursting to catch up.
        t += 1.0
        burst = sum(sender._maybe_send_frame(loud, t + i * 0.001) for i in range(10))
        self.assertEqual(burst, 1)

    async def test_start_stop_pause_and_privacy(self) -> None:
        sock = _FakeSock()
        cap = _FakeCapture([_sine(100.0, amp=0.5)])
        sender = AudioLinkSender(cap, hz=30, socket_factory=lambda: sock)

        await sender.stop()  # idempotent
        await sender.start("127.0.0.1")
        await sender.start("127.0.0.1")  # idempotent
        for _ in range(40):
            if sock.sent:
                break
            await asyncio.sleep(0.01)
        self.assertGreaterEqual(len(sock.sent), 1)
        self.assertEqual(cap.starts, 1)
        self.assertTrue(sock.sent[0][0].startswith(b"A 1 "))
        self.assertLessEqual(len(sock.sent[0][0]), MAX_PACKET_BYTES)

        # Pausing stops capture (privacy requirement); resuming restarts it
        sender.set_paused(True)
        sender.set_paused(True)
        self.assertGreaterEqual(cap.stops, 1)
        self.assertFalse(sender.get_state()["active"])

        sender.set_paused(False)
        sender.set_paused(False)
        await asyncio.sleep(0.03)
        self.assertEqual(cap.starts, 2)
        self.assertTrue(sender.get_state()["active"])

        await sender.stop()
        await sender.stop()
        self.assertTrue(sock.closed)
        self.assertFalse(sender.enabled)
        self.assertIsNone(sender.host)

    async def test_disabled_or_unsupported_never_starts(self) -> None:
        sock = _FakeSock()
        cap = _FakeCapture()
        disabled = AudioLinkSender(cap, AudioLinkConfig(enabled=False, hz=30), socket_factory=lambda: sock)
        await disabled.start("127.0.0.1")
        self.assertFalse(disabled.enabled)
        self.assertEqual(cap.starts, 0)

        unsupported = AudioLinkSender(NullAudioCapture(), socket_factory=lambda: sock)
        await unsupported.start("127.0.0.1")
        self.assertFalse(unsupported.enabled)

    async def test_worker_restarts_after_failures_with_backoff_and_keepalives(self) -> None:
        class FlakyCapture(AudioCapture):
            supported = True

            def __init__(self) -> None:
                self.sample_rate = SAMPLE_RATE
                self.attempts = 0
                self.stops = 0
                self._evt = threading.Event()
                self._sent_audio = False

            def start(self) -> None:
                self.attempts += 1
                self._evt.clear()
                if self.attempts == 1:
                    raise OSError("pipewire restarting")

            def read(self, nframes: int = WINDOW_SIZE):
                if self.attempts == 2:
                    return None  # died unexpectedly right after start
                if not self._sent_audio:
                    self._sent_audio = True
                    return _sine(100.0, amp=0.5)
                self._evt.wait(0.02)
                return array.array("f")

            def stop(self) -> None:
                self.stops += 1
                self._evt.set()

        sock = _FakeSock()
        cap = FlakyCapture()
        sender = AudioLinkSender(
            cap,
            hz=30,
            socket_factory=lambda: sock,
            retry_initial_s=0.02,
            retry_max_s=0.08,
            healthy_reset_s=0.5,
        )
        await sender.start("127.0.0.1")
        for _ in range(100):
            if any(pkt != format_packet(ZERO_FRAME) for pkt, _ in sock.sent):
                break
            await asyncio.sleep(0.01)

        self.assertEqual(cap.attempts, 3)
        self.assertEqual(sender.restarts, 2)
        self.assertEqual(sender.get_state()["restarts"], 2)
        # Keepalives went out during the outage before real audio resumed.
        zero_pkts = [pkt for pkt, _ in sock.sent if pkt == format_packet(ZERO_FRAME)]
        audio_pkts = [pkt for pkt, _ in sock.sent if pkt != format_packet(ZERO_FRAME)]
        self.assertGreaterEqual(len(zero_pkts), 1)
        self.assertGreaterEqual(len(audio_pkts), 1)
        self.assertEqual(sender.last_error, "")  # cleared on successful send after recovery

        await sender.stop()

    async def test_worker_backoff_caps_and_resets_after_healthy_run(self) -> None:
        now = 0.0
        waits: list[float] = []
        errors: list[str] = []

        class ControlledCapture(AudioCapture):
            supported = True

            def __init__(self) -> None:
                self.sample_rate = SAMPLE_RATE
                self.attempt = 0

            def start(self) -> None:
                nonlocal now
                self.attempt += 1
                if self.attempt == 4:
                    now += 35.0  # simulate 35 s of healthy capture before dying

            def read(self, nframes: int = WINDOW_SIZE):
                return None  # die immediately

            def stop(self) -> None:
                pass

        cap = ControlledCapture()
        sender = AudioLinkSender(
            cap,
            hz=30,
            socket_factory=_FakeSock,
            clock=lambda: now,
            retry_initial_s=0.5,
            retry_max_s=1.5,
            healthy_reset_s=30.0,
        )

        def fake_wait(delay_s: float) -> bool:
            waits.append(delay_s)
            errors.append(sender.last_error)
            if len(waits) >= 5:
                sender._stop_evt.set()
                return True
            return False

        sender._wait_with_keepalive = fake_wait  # type: ignore[method-assign]
        sender._worker_loop()

        # 0.5 -> 1.0 -> 1.5 (capped) -> healthy 35 s resets to 0.5 -> 1.0
        self.assertEqual(waits, [0.5, 1.0, 1.5, 0.5, 1.0])
        self.assertEqual(sender.restarts, 4)
        self.assertTrue(all(err == "audio capture stopped unexpectedly" for err in errors))

    async def test_wait_with_keepalive_preserves_last_error(self) -> None:
        sock = _FakeSock()
        sender = AudioLinkSender(_FakeCapture(), hz=30, socket_factory=lambda: sock)
        sender.enabled = True
        sender.host = "127.0.0.1"
        sender._open_socket()
        sender.last_error = "audio capture stopped unexpectedly"
        self.assertFalse(sender._wait_with_keepalive(0.02))
        self.assertGreaterEqual(len(sock.sent), 1)
        self.assertEqual(sock.sent[0][0], format_packet(ZERO_FRAME))
        self.assertEqual(sender.last_error, "audio capture stopped unexpectedly")
        await sender.stop()


class OsLayerAndConfigTests(unittest.TestCase):
    def test_oslayer_caps_and_factories(self) -> None:
        self.assertTrue(oslayer.select("linux").caps.audio_capture)
        self.assertTrue(oslayer.select("win32").caps.audio_capture)
        self.assertFalse(oslayer.select("darwin").caps.audio_capture)

        self.assertIsInstance(oslayer.select("linux").audio_capture(), LinuxAudioCapture)
        self.assertIsInstance(oslayer.select("win32").audio_capture(), WindowsAudioCapture)
        null_cap = NullLayer().audio_capture()
        self.assertIsInstance(null_cap, NullAudioCapture)
        self.assertFalse(null_cap.supported)

    def test_config_round_trip_and_clamping(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.toml"
            cfg = AppConfig.load(p)
            self.assertTrue(cfg.audio_link.enabled)
            self.assertEqual(cfg.audio_link.hz, 30)

            p.write_text("[audio_link]\nenabled = false\nhz = 1\n", encoding="utf-8")
            low = AppConfig.load(p)
            self.assertFalse(low.audio_link.enabled)
            self.assertEqual(low.audio_link.hz, 5)

            p.write_text("[audio_link]\nenabled = true\nhz = 999\n", encoding="utf-8")
            high = AppConfig.load(p)
            self.assertTrue(high.audio_link.enabled)
            self.assertEqual(high.audio_link.hz, 40)

            p.write_text("[audio_link]\nhz = nan\n", encoding="utf-8")
            self.assertEqual(AppConfig.load(p).audio_link.hz, 30)

            p.write_text('[audio_link]\nhz = "fast"\n', encoding="utf-8")
            self.assertEqual(AppConfig.load(p).audio_link.hz, 30)

            custom = AppConfig(config_path=p, audio_link=AudioLinkConfig(enabled=False, hz=24))
            custom.save()
            reloaded = AppConfig.load(p)
            self.assertFalse(reloaded.audio_link.enabled)
            self.assertEqual(reloaded.audio_link.hz, 24)


class ControllerAudioLinkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        d = Path(self._tmp.name)
        self.cfg_path = d / "lumitron.json"
        self.state_path = d / "state.json"
        self.cfg_path.write_text('{"selection": {"scene": "forest"}}', encoding="utf-8")
        self.ctl = LumitronController(
            lambda: Inputs(),
            config_path=self.cfg_path,
            state_path=self.state_path,
            udp_port=0,
            tcp_port=0,
        )
        self.wants: list[bool] = []

        async def on_want(want: bool) -> None:
            self.wants.append(want)

        self.ctl.on_audio_want = on_want

    async def test_wants_audio_states_and_callbacks(self) -> None:
        self.assertEqual(AUDIO_SCENES, frozenset({"aurora"}))

        self.ctl.file.selection = "aurora"
        self.assertEqual(self.ctl.active_scene(), "aurora")
        self.assertFalse(self.ctl.wants_audio())  # no host yet

        # Direct selection with host present
        self.ctl.host = "192.168.1.50"
        self.assertTrue(self.ctl.wants_audio())
        await self.ctl._sync_audio()
        self.assertEqual(self.wants, [True])

        # Panel switches to another scene
        self.ctl.panel = {"scene": "fire"}
        self.assertFalse(self.ctl.wants_audio())
        await self.ctl._sync_audio()
        self.assertEqual(self.wants, [True, False])

        # Random rotation into aurora -> True; away -> False
        self.ctl.file.selection = "random"
        self.ctl.panel = {"scene": "random", "playing": "aurora"}
        self.assertTrue(self.ctl.wants_audio())
        await self.ctl._sync_audio()
        self.assertEqual(self.wants, [True, False, True])

        self.ctl.panel = {"scene": "random", "playing": "lava"}
        self.assertFalse(self.ctl.wants_audio())
        await self.ctl._sync_audio()
        self.assertEqual(self.wants, [True, False, True, False])

        # Play lease into aurora while selection is forest -> True
        self.ctl.file.selection = "forest"
        self.ctl.panel = {"scene": "aurora"}
        self.assertTrue(self.ctl.wants_audio())
        await self.ctl._sync_audio()
        self.assertEqual(self.wants, [True, False, True, False, True])

        # Sleep -> False
        await self.ctl.on_sleep("sleep")
        self.assertFalse(self.ctl.wants_audio())
        self.assertEqual(self.wants[-1], False)

        # Resume with pc link disabled -> False
        self.ctl.on_resume()
        self.ctl.file.pc.enabled = False
        self.assertFalse(self.ctl.wants_audio())

    @unittest.skipUnless(HAS_WEBSOCKETS, "daemon requires websockets dependency")
    async def test_daemon_wiring_and_status(self) -> None:
        from lumitron_host.daemon import LGC6Daemon

        d = LGC6Daemon.__new__(LGC6Daemon)
        d.cfg = AppConfig(audio_link=AudioLinkConfig(enabled=True, hz=30))
        d.os = SimpleNamespace(name="linux", caps=SimpleNamespace(audio_capture=True))
        d.screen_locked = False
        d.suspending = False
        d.mouse_tracker = mock.Mock()
        d.screen_mirror = mock.Mock()
        d.lumitron = SimpleNamespace(host="127.0.0.1")
        d.audio_link_sender = AudioLinkSender(
            _FakeCapture(),
            d.cfg.audio_link,
            port=AUDIO_LINK_PORT,
            socket_factory=_FakeSock,
        )

        await d._set_audio_streaming(True)
        self.assertTrue(d.audio_link_sender.enabled)
        self.assertEqual(d.audio_link_sender.host, "127.0.0.1")

        d.screen_locked = True
        d._sync_mouse_pause()
        self.assertTrue(d.audio_link_sender.paused)

        d.screen_locked = False
        d._sync_mouse_pause()
        self.assertFalse(d.audio_link_sender.paused)

        state = d.audio_link_sender.get_state()
        self.assertEqual(state["udp_port"], AUDIO_LINK_PORT)
        self.assertTrue(state["active"])

        await d._set_audio_streaming(False)
        self.assertFalse(d.audio_link_sender.enabled)


if __name__ == "__main__":
    unittest.main()
