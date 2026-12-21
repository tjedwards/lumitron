"""Send-only UDP system telemetry streamer for the Lumitron ``lava`` scene (UDP 5009)."""

from __future__ import annotations

import asyncio
import logging
import math
import socket
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from .oslayer.base import SystemTelemetry, TelemetrySample

if TYPE_CHECKING:
    from .config import TelemetryConfig

logger = logging.getLogger("lumitron_host.telemetry")

TELEMETRY_PORT = 5009
DEFAULT_HZ = 2.0
MIN_HZ = 0.5
MAX_HZ = 5.0


def _clamp_hz(hz: float) -> float:
    if not math.isfinite(hz):
        return DEFAULT_HZ
    return max(MIN_HZ, min(MAX_HZ, float(hz)))


def _clamp_int(val: float, lo: int, hi: int) -> int:
    if not math.isfinite(val):
        return lo
    return max(lo, min(hi, round(val)))


def format_packet(sample: TelemetrySample) -> bytes:
    """Format one ``TelemetrySample`` into the frozen ASCII wire datagram (``T 1 ...\\n``)."""
    cpu_x10 = _clamp_int(sample.cpu * 1000.0, 0, 1000) if math.isfinite(sample.cpu) else 0
    if sample.temp_c is None or not math.isfinite(sample.temp_c):
        temp_c_x10 = -1
    else:
        temp_c_x10 = _clamp_int(sample.temp_c * 10.0, 0, 1500)
    rx_kbs = max(0, round(sample.rx_bytes_per_s / 1024.0)) if math.isfinite(sample.rx_bytes_per_s) else 0
    tx_kbs = max(0, round(sample.tx_bytes_per_s / 1024.0)) if math.isfinite(sample.tx_bytes_per_s) else 0
    if sample.mem is None or not math.isfinite(sample.mem):
        mem_x10 = -1
    else:
        mem_x10 = _clamp_int(sample.mem * 1000.0, 0, 1000)
    return f"T 1 {cpu_x10} {temp_c_x10} {rx_kbs} {tx_kbs} {mem_x10}\n".encode("ascii")


def _default_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, 0x10)
    except OSError:
        pass
    return sock


class TelemetrySender:
    """Unicast send-only UDP telemetry loop for the paired Lumitron panel."""

    def __init__(
        self,
        telemetry: SystemTelemetry,
        cfg: TelemetryConfig | None = None,
        *,
        hz: float | None = None,
        port: int = TELEMETRY_PORT,
        enabled: bool | None = None,
        socket_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._telemetry = telemetry
        self.cfg = cfg
        self.config_enabled = bool(cfg.enabled if enabled is None and cfg is not None else (True if enabled is None else enabled))
        raw_hz = cfg.hz if hz is None and cfg is not None else (DEFAULT_HZ if hz is None else hz)
        self.hz = _clamp_hz(float(raw_hz))
        self.port = int(port)
        self._socket_factory = socket_factory or _default_socket

        self.enabled: bool = False
        self.paused: bool = False
        self.host: str | None = None
        self.packets_sent: int = 0
        self.last_error: str = ""

        self._sock: Any = None
        self._task: asyncio.Task[None] | None = None

    async def start(self, host: str) -> None:
        """Start streaming to ``host`` (idempotent; updates ``host`` if already running)."""
        if not self.config_enabled or not host or not getattr(self._telemetry, "supported", False):
            return
        self.host = host
        if self._task is not None and not self._task.done():
            self.enabled = True
            return
        self.enabled = True
        self._open_socket()
        self._telemetry.reset()
        self._task = asyncio.create_task(self._run_loop())
        logger.info("Telemetry UDP sender started (target=%s:%d, hz=%.2g)", self.host, self.port, self.hz)

    async def stop(self) -> None:
        """Stop streaming and close the UDP socket (idempotent)."""
        was_running = self.enabled or self._task is not None or self._sock is not None
        self.enabled = False
        self.host = None
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._close_socket()
        if was_running:
            logger.info("Telemetry UDP sender stopped")

    def set_paused(self, paused: bool) -> None:
        """Pause or resume sending without tearing down the task (idempotent)."""
        want = bool(paused)
        if want == self.paused:
            return
        self.paused = want
        if not want:
            self._telemetry.reset()

    def pause(self) -> None:
        self.set_paused(True)

    def resume(self) -> None:
        self.set_paused(False)

    def get_state(self) -> dict[str, Any]:
        return {
            "available": bool(getattr(self._telemetry, "supported", False)),
            "config_enabled": self.config_enabled,
            "enabled": self.enabled,
            "active": bool(self.enabled and not self.paused and self.host and self.config_enabled),
            "paused": self.paused,
            "target_host": self.host,
            "udp_port": self.port,
            "hz": self.hz,
            "packets_sent": self.packets_sent,
            "error": self.last_error,
        }

    def _open_socket(self) -> None:
        if self._sock is None:
            self._sock = self._socket_factory()

    def _close_socket(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _send_once(self) -> None:
        if self.paused or not self.enabled or not self.host or self._sock is None:
            return
        try:
            sample = self._telemetry.sample()
            pkt = format_packet(sample)
            self._sock.sendto(pkt, (self.host, self.port))
            self.packets_sent += 1
            self.last_error = ""
        except Exception as e:  # a sampling/parse error must not kill the loop; the next tick retries
            self.last_error = str(e)
            logger.debug("Telemetry UDP send to %s:%d failed: %s", self.host, self.port, e)

    async def _run_loop(self) -> None:
        interval = 1.0 / self.hz
        # Prime delta-based counters (CPU, network) so the first datagram has real rates.
        if not self.paused:
            try:
                self._telemetry.sample()
            except Exception as e:
                logger.debug("Telemetry initial sample failed: %s", e)
        try:
            while self.enabled:
                await asyncio.sleep(interval)
                self._send_once()
        except asyncio.CancelledError:
            pass
