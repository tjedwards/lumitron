"""Linux loopback audio capture via ``parec`` (default) with ``pw-record`` fallback.

Both tools read the default output sink's monitor stream as raw signed 16-bit little-endian mono PCM
at 16 kHz. A human-readable stream/client name ("Lumitron aurora") is attached so users can see
which process is capturing in pavucontrol / PipeWire graph tools.
"""

from __future__ import annotations

import array
import json
import logging
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from ..base import AudioCapture

logger = logging.getLogger("lumitron_host.oslayer.linux.audio_capture")

DEFAULT_SAMPLE_RATE = 16000
DEFAULT_LATENCY_MS = 30
DEFAULT_STREAM_NAME = "Lumitron aurora"
DEFAULT_MONITOR = "@DEFAULT_MONITOR@"
_INV_S16 = 1.0 / 32768.0
_STOP_WAIT_S = 0.5
_EARLY_EXIT_S = 1.0


def build_parec_cmd(
    executable: str,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    device: str = DEFAULT_MONITOR,
    latency_ms: int = DEFAULT_LATENCY_MS,
    stream_name: str = DEFAULT_STREAM_NAME,
) -> list[str]:
    """Command line for ``parec`` capturing raw mono s16le PCM from the default sink monitor."""
    return [
        executable,
        "--raw",
        "--format=s16le",
        f"--rate={int(sample_rate)}",
        "--channels=1",
        f"--device={device}",
        f"--latency-msec={int(latency_ms)}",
        f"--client-name={stream_name}",
        f"--stream-name={stream_name}",
    ]


def build_pw_record_cmd(
    executable: str,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    latency_ms: int = DEFAULT_LATENCY_MS,
    stream_name: str = DEFAULT_STREAM_NAME,
) -> list[str]:
    """Command line for ``pw-record`` capturing raw mono s16le PCM from the default sink monitor."""
    props = json.dumps(
        {
            "stream.capture.sink": True,
            "application.name": stream_name,
            "media.name": stream_name,
        }
    )
    return [
        executable,
        "--rate",
        str(int(sample_rate)),
        "--channels",
        "1",
        "--format",
        "s16",
        "--latency",
        f"{int(latency_ms)}ms",
        "-P",
        props,
        "-",
    ]


def capture_candidates(
    *,
    which: Callable[[str], str | None] = shutil.which,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    device: str = DEFAULT_MONITOR,
    latency_ms: int = DEFAULT_LATENCY_MS,
    stream_name: str = DEFAULT_STREAM_NAME,
) -> list[tuple[str, list[str]]]:
    """Available Linux loopback capture commands in priority order: ``parec``, then ``pw-record``."""
    out: list[tuple[str, list[str]]] = []
    parec = which("parec")
    if parec:
        out.append(
            (
                "parec",
                build_parec_cmd(
                    parec,
                    sample_rate=sample_rate,
                    device=device,
                    latency_ms=latency_ms,
                    stream_name=stream_name,
                ),
            )
        )
    pw_record = which("pw-record")
    if pw_record:
        out.append(
            (
                "pw-record",
                build_pw_record_cmd(
                    pw_record,
                    sample_rate=sample_rate,
                    latency_ms=latency_ms,
                    stream_name=stream_name,
                ),
            )
        )
    return out


def select_linux_capture_cmd(
    *,
    which: Callable[[str], str | None] = shutil.which,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    device: str = DEFAULT_MONITOR,
    latency_ms: int = DEFAULT_LATENCY_MS,
    stream_name: str = DEFAULT_STREAM_NAME,
) -> tuple[str, list[str]] | None:
    """Return ``(backend_name, argv)`` for the preferred available capturer, or ``None``."""
    candidates = capture_candidates(
        which=which,
        sample_rate=sample_rate,
        device=device,
        latency_ms=latency_ms,
        stream_name=stream_name,
    )
    return candidates[0] if candidates else None


def s16le_to_float_array(data: bytes) -> array.array[float]:
    """Convert signed 16-bit little-endian mono PCM bytes into normalized ``array('f')``."""
    even_len = len(data) & ~1
    if even_len <= 0:
        return array.array("f")
    pcm = array.array("h")
    pcm.frombytes(data[:even_len])
    if sys.byteorder != "little":
        pcm.byteswap()
    inv = _INV_S16
    return array.array("f", (s * inv for s in pcm))


class LinuxAudioCapture(AudioCapture):
    """Captures the default output sink's monitor stream using ``parec`` or ``pw-record``."""

    def __init__(
        self,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        *,
        device: str = DEFAULT_MONITOR,
        latency_ms: int = DEFAULT_LATENCY_MS,
        stream_name: str = DEFAULT_STREAM_NAME,
        which: Callable[[str], str | None] = shutil.which,
        popen: Callable[..., Any] = subprocess.Popen,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self._device = device
        self._latency_ms = int(latency_ms)
        self._stream_name = stream_name
        self._which = which
        self._popen = popen
        self._clock = clock
        self._lock = threading.Lock()
        self._proc: Any = None
        self._backend: str | None = None
        self._stopped = False
        self._failed_backends: set[str] = set()
        self._backend_started_at: float = 0.0
        self._first_read_done: bool = False

    @property
    def supported(self) -> bool:
        return self._which("parec") is not None or self._which("pw-record") is not None

    @property
    def backend(self) -> str | None:
        return self._backend

    def start(self) -> None:
        candidates = capture_candidates(
            which=self._which,
            sample_rate=self.sample_rate,
            device=self._device,
            latency_ms=self._latency_ms,
            stream_name=self._stream_name,
        )
        if not candidates:
            raise RuntimeError("No Linux audio capture tool found (install parec or pw-record)")
        # Try backends that have not exited early first so a dead parec never shadows pw-record.
        unfailed = [c for c in candidates if c[0] not in self._failed_backends]
        if not unfailed:
            self._failed_backends.clear()
            ordered = candidates
        else:
            failed = [c for c in candidates if c[0] in self._failed_backends]
            ordered = unfailed + failed
        last_err: Exception | None = None
        for name, cmd in ordered:
            try:
                proc = self._popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
            except OSError as e:
                last_err = e
                self._failed_backends.add(name)
                logger.warning("Failed starting %s for aurora audio capture: %s", name, e)
                continue
            with self._lock:
                self._proc = proc
                self._backend = name
                self._stopped = False
                self._backend_started_at = self._clock()
                self._first_read_done = False
            logger.info("Linux audio capture started via %s (%d Hz mono)", name, self.sample_rate)
            return
        raise RuntimeError(f"Failed to start loopback audio capture: {last_err}")

    def read(self, nframes: int = 512) -> array.array[float] | None:
        with self._lock:
            proc = self._proc
            stopped = self._stopped
            backend = self._backend
            started_at = self._backend_started_at
            first_read = not self._first_read_done
        if stopped or proc is None or proc.stdout is None:
            return None
        need = max(1, int(nframes)) * 2
        try:
            raw = proc.stdout.read(need)
        except (OSError, ValueError):
            raw = b""
        if first_read:
            with self._lock:
                self._first_read_done = True
                still_running = not self._stopped
            if not raw and still_running and backend is not None:
                try:
                    exited = proc.poll() is not None
                except OSError:
                    exited = True
                if exited and (self._clock() - started_at) <= _EARLY_EXIT_S:
                    self._failed_backends.add(backend)
                    logger.warning(
                        "Linux audio capture backend %s exited immediately; will try fallback next",
                        backend,
                    )
        if not raw:
            return None
        return s16le_to_float_array(raw)

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            proc, self._proc = self._proc, None
            self._backend = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
        except OSError:
            pass
        stdout = getattr(proc, "stdout", None)
        if stdout is not None:
            try:
                stdout.close()
            except OSError:
                pass
        try:
            proc.wait(timeout=_STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=_STOP_WAIT_S)
            except (subprocess.TimeoutExpired, OSError):
                pass
        except OSError:
            pass
