"""Audio analysis and send-only UDP streamer for the Lumitron ``aurora`` scene (UDP 5010).

Wire format ("audio stream v1", ASCII, newline-terminated, <= 64 bytes):

    A 1 <level> <flux> <b0> <b1> <b2> <b3> <b4> <b5> <b6> <b7>\\n

All 10 values are integers ``0..255``. Raw audio never leaves this process.
"""

from __future__ import annotations

import array
import asyncio
import logging
import math
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .oslayer.base import AudioCapture

if TYPE_CHECKING:
    from .config import AudioLinkConfig

logger = logging.getLogger("lumitron_host.audio_link")

AUDIO_LINK_PORT = 5010
STREAM_VERSION = 1
DEFAULT_HZ = 30
MIN_HZ = 5
MAX_HZ = 40
SAMPLE_RATE = 16000
WINDOW_SIZE = 512  # ~32 ms at 16 kHz (power of 2 for radix-2 FFT)
MAX_PACKET_BYTES = 64

SILENCE_TIMEOUT_S = 2.0
KEEPALIVE_HZ = 2.0
# WASAPI delivers ~10 ms packets, so polls between them come back empty even while sound plays.
# Only a gap longer than this counts as silence.
EMPTY_READ_GRACE_S = 0.1
_JOIN_TIMEOUT_S = 1.5
RETRY_INITIAL_S = 0.5
RETRY_MAX_S = 10.0
HEALTHY_RESET_S = 30.0

BAND_EDGES_HZ: tuple[tuple[float, float], ...] = (
    (60.0, 120.0),
    (120.0, 250.0),
    (250.0, 500.0),
    (500.0, 1000.0),
    (1000.0, 2000.0),
    (2000.0, 3000.0),
    (3000.0, 4500.0),
    (4500.0, 7000.0),
)
NUM_BANDS = len(BAND_EDGES_HZ)

# Noise gates & slow AGC constants (tuned for normalized FFT magnitude, full-scale sine ~1.0).
_GATE_RMS = 0.004          # ~-48 dBFS overall silence gate
_BAND_GATE = 0.002         # suppresses Hann sidelobe bleed into distant bands
_FLUX_GATE = 0.008         # ignores tiny steady-state bin phase drift
_LEVEL_MIN_ENV = 0.006
_BAND_MIN_ENV = 0.004
_FLUX_MIN_ENV = 0.08
_AGC_DECAY = 0.994         # ~3.8 s half-life at 30 Hz
_LEVEL_SMOOTH = 0.5        # gentle smoothing on overall loudness


@dataclass(frozen=True)
class AudioFrame:
    """One analyzed frame of audio features ready for the wire (all ints 0..255)."""

    level: int = 0
    flux: int = 0
    bands: tuple[int, ...] = (0,) * NUM_BANDS


ZERO_FRAME = AudioFrame()


def clamp_hz(hz: float | int) -> int:
    try:
        val = float(hz)
    except (TypeError, ValueError):
        return DEFAULT_HZ
    if not math.isfinite(val):
        return DEFAULT_HZ
    return max(MIN_HZ, min(MAX_HZ, round(val)))


def _clamp_byte(val: Any) -> int:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(f):
        return 0
    return max(0, min(255, round(f)))


def format_packet(frame: AudioFrame) -> bytes:
    """Format one ``AudioFrame`` into the ``A 1 ...\\n`` ASCII datagram (always <= 64 bytes)."""
    level = _clamp_byte(frame.level)
    flux = _clamp_byte(frame.flux)
    raw_bands = list(frame.bands)[:NUM_BANDS]
    if len(raw_bands) < NUM_BANDS:
        raw_bands.extend([0] * (NUM_BANDS - len(raw_bands)))
    bands = " ".join(str(_clamp_byte(b)) for b in raw_bands)
    pkt = f"A {STREAM_VERSION} {level} {flux} {bands}\n".encode("ascii")
    if len(pkt) > MAX_PACKET_BYTES:
        raise ValueError(f"audio packet exceeds {MAX_PACKET_BYTES} bytes: {len(pkt)}")
    return pkt


def _try_numpy() -> Any:
    try:
        import numpy as np  # type: ignore[import-not-found]

        return np
    except ImportError:
        return None


def _build_bitrev(n: int) -> list[int]:
    bits = n.bit_length() - 1
    table = [0] * n
    for i in range(n):
        rev = 0
        x = i
        for _ in range(bits):
            rev = (rev << 1) | (x & 1)
            x >>= 1
        table[i] = rev
    return table


def _build_twiddles(n: int) -> list[tuple[int, list[float], list[float]]]:
    """Precomputed stage (half_size, cos_table, sin_table) for iterative Cooley-Tukey radix-2 FFT."""
    stages: list[tuple[int, list[float], list[float]]] = []
    size = 2
    while size <= n:
        half = size // 2
        angle = -2.0 * math.pi / size
        cos_t = [math.cos(angle * j) for j in range(half)]
        sin_t = [math.sin(angle * j) for j in range(half)]
        stages.append((half, cos_t, sin_t))
        size *= 2
    return stages


def _build_band_bins(sample_rate: int, window_size: int) -> list[tuple[int, int]]:
    """Map each frequency band in ``BAND_EDGES_HZ`` to half-open FFT bin range ``[lo, hi)``."""
    nyquist_bins = window_size // 2
    bin_hz = sample_rate / float(window_size)
    ranges: list[tuple[int, int]] = []
    for f_lo, f_hi in BAND_EDGES_HZ:
        lo = max(1, int(math.ceil(f_lo / bin_hz)))
        hi = min(nyquist_bins + 1, int(math.ceil(f_hi / bin_hz)))
        if hi <= lo:
            center = max(1, min(nyquist_bins, round(((f_lo + f_hi) * 0.5) / bin_hz)))
            lo, hi = center, center + 1
        ranges.append((lo, hi))
    return ranges


class AudioAnalyzer:
    """Windowed FFT analyzer producing overall loudness, positive spectral flux, and 8 AGC'd bands.

    Pure Python by default (stdlib ``math`` only); uses ``numpy`` automatically when installed
    unless ``use_numpy=False``.
    """

    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE,
        window_size: int = WINDOW_SIZE,
        *,
        use_numpy: bool | None = None,
        decay: float = _AGC_DECAY,
    ) -> None:
        if window_size < 16 or (window_size & (window_size - 1)) != 0:
            raise ValueError(f"window_size must be a power of 2 >= 16 (got {window_size})")
        self.sample_rate = int(sample_rate)
        self.window_size = int(window_size)
        self._inv_scale = 2.0 / float(self.window_size)
        self._decay = float(decay)

        self._window: list[float] = [
            0.5 * (1.0 - math.cos(2.0 * math.pi * i / (self.window_size - 1)))
            for i in range(self.window_size)
        ]
        self._band_bins = _build_band_bins(self.sample_rate, self.window_size)
        self._min_bin = min(lo for lo, _ in self._band_bins)
        self._max_bin = max(hi for _, hi in self._band_bins)
        self._bitrev = _build_bitrev(self.window_size)
        self._stages = _build_twiddles(self.window_size)

        if use_numpy is None:
            self._np = _try_numpy()
        elif use_numpy:
            self._np = _try_numpy()
        else:
            self._np = None
        self._np_window = (
            self._np.asarray(self._window, dtype=self._np.float32) if self._np is not None else None
        )

        self._re = [0.0] * self.window_size
        self._im = [0.0] * self.window_size
        self._prev_mag: list[float] = [0.0] * self._max_bin
        self._level_env = _LEVEL_MIN_ENV
        self._band_env: list[float] = [_BAND_MIN_ENV] * NUM_BANDS
        self._flux_env = _FLUX_MIN_ENV
        self._level_smooth = 0.0

    def reset(self) -> None:
        self._prev_mag = [0.0] * self._max_bin
        self._level_env = _LEVEL_MIN_ENV
        self._band_env = [_BAND_MIN_ENV] * NUM_BANDS
        self._flux_env = _FLUX_MIN_ENV
        self._level_smooth = 0.0

    def analyze(self, samples: Any) -> AudioFrame:
        """Analyze ``window_size`` mono samples in [-1, 1] and return one ``AudioFrame``."""
        n = self.window_size
        if len(samples) < n:
            return ZERO_FRAME
        if len(samples) > n:
            samples = samples[-n:]

        if self._np is not None:
            return self._analyze_numpy(samples)
        return self._analyze_python(samples)

    def _finish_frame(self, rms: float, mag: list[float]) -> AudioFrame:
        decay = self._decay
        if rms < _GATE_RMS:
            # Silence: decay AGC gently and clear previous spectrum so the next onset spikes cleanly.
            self._level_env = max(_LEVEL_MIN_ENV, self._level_env * decay)
            self._flux_env = max(_FLUX_MIN_ENV, self._flux_env * decay)
            for i in range(NUM_BANDS):
                self._band_env[i] = max(_BAND_MIN_ENV, self._band_env[i] * decay)
            self._level_smooth = 0.0
            prev = self._prev_mag
            for k in range(self._min_bin, self._max_bin):
                prev[k] = 0.0
            return ZERO_FRAME

        # Overall loudness with slow peak-following AGC.
        if rms > self._level_env:
            self._level_env = rms
        else:
            self._level_env = max(_LEVEL_MIN_ENV, self._level_env * decay)
        level_norm = min(1.0, rms / self._level_env)
        self._level_smooth += _LEVEL_SMOOTH * (level_norm - self._level_smooth)
        level_u8 = max(1, min(255, round(self._level_smooth * 255.0)))

        # Per-band RMS energy (Parseval sum inside each log band) with independent slow AGC.
        band_vals: list[int] = [0] * NUM_BANDS
        band_env = self._band_env
        for i, (lo, hi) in enumerate(self._band_bins):
            acc = 0.0
            for k in range(lo, hi):
                m = mag[k]
                acc += m * m
            energy = math.sqrt(acc)
            if energy < _BAND_GATE:
                band_env[i] = max(_BAND_MIN_ENV, band_env[i] * decay)
                band_vals[i] = 0
            else:
                if energy > band_env[i]:
                    band_env[i] = energy
                else:
                    band_env[i] = max(_BAND_MIN_ENV, band_env[i] * decay)
                band_vals[i] = min(255, round((energy / band_env[i]) * 255.0))

        # Positive spectral flux across active bands.
        prev = self._prev_mag
        flux_raw = 0.0
        for k in range(self._min_bin, self._max_bin):
            m = mag[k]
            diff = m - prev[k]
            if diff > 0.0:
                flux_raw += diff
            prev[k] = m

        flux_floor = max(_FLUX_MIN_ENV, self._level_env * 0.25)
        if flux_raw < _FLUX_GATE:
            self._flux_env = max(flux_floor, self._flux_env * decay)
            flux_u8 = 0
        else:
            if flux_raw > self._flux_env:
                self._flux_env = flux_raw
            else:
                self._flux_env = max(flux_floor, self._flux_env * decay)
            flux_u8 = min(255, round((flux_raw / self._flux_env) * 255.0))

        return AudioFrame(level=level_u8, flux=flux_u8, bands=tuple(band_vals))

    def _analyze_numpy(self, samples: Any) -> AudioFrame:
        np = self._np
        arr = np.asarray(samples, dtype=np.float32)
        rms = float(np.sqrt(np.mean(arr * arr)))
        if rms < _GATE_RMS:
            return self._finish_frame(rms, self._prev_mag)
        spec = np.fft.rfft(arr * self._np_window)
        mags = np.abs(spec[: self._max_bin]) * self._inv_scale
        return self._finish_frame(rms, mags.tolist())

    def _analyze_python(self, samples: Any) -> AudioFrame:
        n = self.window_size
        win = self._window
        bitrev = self._bitrev
        re = self._re
        im = self._im

        # Compute RMS and load bit-reversed, Hann-windowed samples in one pass.
        sq_sum = 0.0
        for i in range(n):
            s = samples[i]
            sq_sum += s * s
            j = bitrev[i]
            re[j] = s * win[i]
            im[j] = 0.0
        rms = math.sqrt(sq_sum / n)
        if rms < _GATE_RMS:
            return self._finish_frame(rms, self._prev_mag)

        # Iterative in-place Cooley-Tukey radix-2 FFT.
        for half, cos_t, sin_t in self._stages:
            step = half << 1
            for start in range(0, n, step):
                for j in range(half):
                    a = start + j
                    b = a + half
                    wr = cos_t[j]
                    wi = sin_t[j]
                    br = re[b]
                    bi = im[b]
                    tr = wr * br - wi * bi
                    ti = wr * bi + wi * br
                    ar = re[a]
                    ai = im[a]
                    re[b] = ar - tr
                    im[b] = ai - ti
                    re[a] = ar + tr
                    im[a] = ai + ti

        inv = self._inv_scale
        sqrt = math.sqrt
        mag = [0.0] * self._max_bin
        for k in range(self._min_bin, self._max_bin):
            rk = re[k]
            ik = im[k]
            mag[k] = sqrt(rk * rk + ik * ik) * inv
        return self._finish_frame(rms, mag)


def _default_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, 0x10)
    except OSError:
        pass
    return sock


class AudioLinkSender:
    """Unicast send-only UDP audio-feature streamer for the ``aurora`` scene.

    Capture and FFT analysis run on a dedicated daemon thread so the asyncio loop never blocks.
    Pausing (screen lock / suspend) stops capture cleanly to uphold the privacy guarantee.
    """

    def __init__(
        self,
        capture: AudioCapture,
        cfg: AudioLinkConfig | None = None,
        *,
        hz: int | float | None = None,
        port: int = AUDIO_LINK_PORT,
        enabled: bool | None = None,
        socket_factory: Callable[[], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        analyzer: AudioAnalyzer | None = None,
        retry_initial_s: float = RETRY_INITIAL_S,
        retry_max_s: float = RETRY_MAX_S,
        healthy_reset_s: float = HEALTHY_RESET_S,
    ) -> None:
        self._capture = capture
        self.cfg = cfg
        self.config_enabled = bool(
            cfg.enabled if enabled is None and cfg is not None else (True if enabled is None else enabled)
        )
        raw_hz = cfg.hz if hz is None and cfg is not None else (DEFAULT_HZ if hz is None else hz)
        self.hz = clamp_hz(raw_hz)
        self.port = int(port)
        self._socket_factory = socket_factory or _default_socket
        self._clock = clock
        self._analyzer = analyzer or AudioAnalyzer(sample_rate=getattr(capture, "sample_rate", SAMPLE_RATE))
        self._retry_initial_s = max(0.01, float(retry_initial_s))
        self._retry_max_s = max(self._retry_initial_s, float(retry_max_s))
        self._healthy_reset_s = max(0.01, float(healthy_reset_s))

        self.enabled: bool = False
        self.paused: bool = False
        self.host: str | None = None
        self.packets_sent: int = 0
        self.restarts: int = 0
        self.last_error: str = ""
        self.silent: bool = True

        self._lock = threading.Lock()
        self._sock: Any = None
        self._thread: threading.Thread | None = None
        self._stop_evt = threading.Event()
        self._last_sound_at: float | None = None
        self._next_send_at: float = 0.0

    def _is_available(self) -> bool:
        return bool(getattr(self._capture, "supported", False))

    async def start(self, host: str) -> None:
        """Start streaming to ``host`` (idempotent; updates ``host`` if already running)."""
        if not self.config_enabled or not host or not self._is_available():
            return
        self.host = host
        self.enabled = True
        self._open_socket()
        if not self.paused:
            self._start_worker()
        logger.info("Audio link UDP sender started (target=%s:%d, hz=%d)", self.host, self.port, self.hz)

    async def stop(self) -> None:
        """Stop capture, join the reader thread, and close the UDP socket (idempotent)."""
        was_running = self.enabled or self._thread is not None or self._sock is not None
        self.enabled = False
        self.host = None
        await asyncio.to_thread(self._stop_worker)
        self._close_socket()
        self.silent = True
        if was_running:
            logger.info("Audio link UDP sender stopped")

    def set_paused(self, paused: bool) -> None:
        """Pause (stops capture for privacy) or resume streaming (idempotent)."""
        want = bool(paused)
        if want == self.paused:
            return
        self.paused = want
        if want:
            self._stop_worker()
        elif self.enabled and self.host and self.config_enabled and self._is_available():
            self._open_socket()
            self._start_worker()

    def pause(self) -> None:
        self.set_paused(True)

    def resume(self) -> None:
        self.set_paused(False)

    def get_state(self) -> dict[str, Any]:
        return {
            "available": self._is_available(),
            "config_enabled": self.config_enabled,
            "enabled": self.enabled,
            "active": bool(self.enabled and not self.paused and self.host and self.config_enabled),
            "paused": self.paused,
            "silent": self.silent,
            "keepalive": bool(self.enabled and not self.paused and self.silent),
            "target_host": self.host,
            "udp_port": self.port,
            "hz": self.hz,
            "packets_sent": self.packets_sent,
            "restarts": self.restarts,
            "error": self.last_error,
        }

    def _open_socket(self) -> None:
        with self._lock:
            if self._sock is None:
                self._sock = self._socket_factory()

    def _close_socket(self) -> None:
        with self._lock:
            sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _start_worker(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_evt.clear()
            self._last_sound_at = None
            self._next_send_at = 0.0
            self.silent = True
            self._analyzer.reset()
            thread = threading.Thread(
                target=self._worker_loop,
                name="lumitron-audio-link",
                daemon=True,
            )
            self._thread = thread
        thread.start()

    def _stop_worker(self) -> None:
        with self._lock:
            thread, self._thread = self._thread, None
            self._stop_evt.set()
        try:
            self._capture.stop()
        except Exception as e:
            logger.debug("Audio capture stop error: %s", e)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=_JOIN_TIMEOUT_S)

    def _advance_slot(self, now: float, interval: float) -> float:
        """Next send time on a fixed grid, so ~31 Hz analysis frames keep a 30 Hz stream (``now + interval``
        made every frame that arrived a hair early wait for the next one: ~21 Hz). Restart the grid after a gap."""
        nxt = self._next_send_at + interval
        return nxt if nxt > now else now + interval

    def _maybe_send_frame(self, frame: AudioFrame, now: float) -> bool:
        """Apply silence-keepalive pacing and send one datagram if due. Returns True if sent."""
        if not self.enabled or self.paused or not self.host:
            return False

        if frame.level > 0:
            waking = self.silent
            self._last_sound_at = now
            self.silent = False
            interval = 1.0 / float(self.hz)
            if not waking and now < self._next_send_at:
                return False
            self._next_send_at = now + interval if waking else self._advance_slot(now, interval)
            out_frame = frame
        else:
            silent_for = SILENCE_TIMEOUT_S if self._last_sound_at is None else (now - self._last_sound_at)
            if silent_for >= SILENCE_TIMEOUT_S:
                self.silent = True
                interval = 1.0 / KEEPALIVE_HZ
            else:
                self.silent = False
                interval = 1.0 / float(self.hz)
            if now < self._next_send_at:
                return False
            self._next_send_at = self._advance_slot(now, interval)
            out_frame = ZERO_FRAME

        return self._send_packet(out_frame)

    def _send_packet(self, frame: AudioFrame, *, clear_error: bool = True) -> bool:
        with self._lock:
            sock = self._sock
            host = self.host
        if sock is None or not host:
            return False
        try:
            pkt = format_packet(frame)
            sock.sendto(pkt, (host, self.port))
            self.packets_sent += 1
            if clear_error:
                self.last_error = ""
            return True
        except BlockingIOError:
            return False
        except Exception as e:
            self.last_error = str(e)
            logger.debug("Audio link UDP send to %s:%d failed: %s", host, self.port, e)
            return False

    def _wait_with_keepalive(self, delay_s: float) -> bool:
        """Sleep up to ``delay_s`` (interruptible by ``_stop_evt``), sending 2 Hz zero keepalives.

        Returns True if ``_stop_evt`` fired while waiting.
        """
        keepalive_interval = 1.0 / KEEPALIVE_HZ
        remaining = max(0.0, float(delay_s))
        while remaining > 0.0 and not self._stop_evt.is_set():
            now = self._clock()
            self.silent = True
            if now >= self._next_send_at:
                # Keep last_error intact while the capture is down and retrying.
                self._send_packet(ZERO_FRAME, clear_error=False)
                self._next_send_at = now + keepalive_interval
            step = min(remaining, max(0.01, self._next_send_at - now), keepalive_interval)
            if self._stop_evt.wait(step):
                return True
            remaining -= step
        return self._stop_evt.is_set()

    def _worker_loop(self) -> None:
        win = self._analyzer.window_size
        buf = array.array("f")
        backoff = self._retry_initial_s

        while not self._stop_evt.is_set():
            started_at = self._clock()
            try:
                self._capture.start()
            except Exception as e:
                if self._stop_evt.is_set():
                    break
                self.last_error = str(e)
                logger.warning("Audio capture failed to start: %s", e)
            else:
                buf = array.array("f")
                self._analyzer.reset()
                last_chunk_at: float | None = None
                try:
                    while not self._stop_evt.is_set():
                        chunk = self._capture.read(win)
                        if self._stop_evt.is_set():
                            break
                        if chunk is None:
                            self.last_error = "audio capture stopped unexpectedly"
                            logger.warning("Audio capture ended unexpectedly")
                            break
                        if len(chunk) > 0:
                            last_chunk_at = self._clock()
                            buf.extend(chunk)
                            if len(buf) >= win:
                                # Analyze the latest window; keep at most one window in the buffer.
                                if len(buf) > win:
                                    del buf[:-win]
                                frame = self._analyzer.analyze(buf)
                                self._maybe_send_frame(frame, self._clock())
                            continue
                        # No samples: a short gap between packets, or real silence (WASAPI loopback
                        # delivers nothing while nothing plays), which still drives keepalives.
                        now = self._clock()
                        if last_chunk_at is None or now - last_chunk_at >= EMPTY_READ_GRACE_S:
                            self._maybe_send_frame(ZERO_FRAME, now)
                except Exception as e:
                    if not self._stop_evt.is_set():
                        self.last_error = str(e)
                        logger.warning("Audio capture loop failed: %s", e)
                finally:
                    try:
                        self._capture.stop()
                    except Exception as e:
                        logger.debug("Audio capture cleanup error: %s", e)

            if self._stop_evt.is_set():
                break

            healthy_for = self._clock() - started_at
            if healthy_for >= self._healthy_reset_s:
                backoff = self._retry_initial_s

            logger.debug("Audio capture retry in %.2fs", backoff)
            if self._wait_with_keepalive(backoff):
                break
            backoff = min(self._retry_max_s, backoff * 2.0)
            self.restarts += 1
