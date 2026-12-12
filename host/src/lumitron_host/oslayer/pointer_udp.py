"""The portable half of the mouse scene: coalesce pointer input and stream it to Lumitron panels over UDP.

Each OS supplies only the input (Linux: evdev in ``linux/mouse.py``; Windows: Raw Input in ``windows/rawmouse.py``)
and its LAN neighbour hints; peer discovery, coalescing, pacing and the keepalive live here.

Wire format (one datagram per flush): ``M <dx> <dy> <wheel> <buttons> <clicks>\\n``. ``buttons`` is the held mask,
``clicks`` the buttons pressed since the last packet (bit 0 left, 1 right, 2 middle, 3 back, 4 forward).

Unicast, not broadcast: 802.11 buffers broadcasts until the next DTIM beacon (100-500 ms of lag), so panels are
found with tiny unicast ``BPING`` probes to LAN neighbours (and a paced /24 sweep when none answers), which also
lets the ``BPONG`` reply back through a stateful firewall.

The UDP socket is read with ``loop.sock_recvfrom`` rather than ``add_reader``, so this works on the Windows
proactor loop as well as on selector loops.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from collections.abc import Callable
from typing import Any

from ..config import MouseConfig
from ..discovery import is_broadcast_or_auto as _is_broadcast_or_auto
from ..discovery import paced_sweep
from .base import PointerTracker

logger = logging.getLogger("lumitron_host.mouse")

BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_BACK, BTN_FORWARD = (1 << i for i in range(5))

PEER_TTL_S = 20.0
PROBE_INTERVAL_S = 3.0
# Idle keepalive: the Lumitron mouse scene starts its offline animation after ~3 s of silence.
KEEPALIVE_S = 1.0


class UdpPointerStream(PointerTracker):
    """Shared state machine. Subclasses implement the four ``_inputs_*`` hooks and call ``_add_motion`` /
    ``_set_button`` (from the event loop thread) as input arrives."""

    def __init__(self, cfg: MouseConfig, neighbour_ips: Callable[[], list[str]]):
        self.cfg = cfg
        self.enabled: bool = bool(cfg.enabled)
        self.paused: bool = False
        self._neighbour_ips = neighbour_ips
        self._scope: Callable[[], set[str]] | None = None

        self._loop: asyncio.AbstractEventLoop | None = None
        self._sock: socket.socket | None = None
        self._recv_task: asyncio.Task[None] | None = None
        self._rescan_task: asyncio.Task[None] | None = None
        self._keepalive_task: asyncio.Task[None] | None = None
        self._flush_handle: asyncio.TimerHandle | None = None

        # Auto-discovered unicast peers: ip -> last_pong_monotonic_ts
        self._peers: dict[str, float] = {}
        self._last_probe_ts: float = 0.0
        self._last_sweep_ts: float = 0.0
        self._sweep_task: asyncio.Task[None] | None = None

        # Pending coalesced state
        self._dx: int = 0
        self._dy: int = 0
        self._wheel: int = 0
        self._buttons: int = 0
        self._clicks: int = 0
        self._dirty: bool = False
        self._last_flush_ts: float = 0.0

        # Status diagnostics
        self.permission_denied: bool = False
        self.last_error: str = ""
        self._packets_sent: int = 0

    # ------------------------------------------------------------------ input hooks (per OS)
    async def _inputs_attach(self) -> None:
        """Start (or refresh, on every rescan) the OS input source; set ``last_error`` when there is none."""
        raise NotImplementedError

    async def _inputs_detach(self) -> None:
        raise NotImplementedError

    def _inputs_count(self) -> int:
        """Pointing devices currently feeding us (``active`` in the state needs at least one)."""
        raise NotImplementedError

    def _inputs_reset(self) -> None:
        """Drop input buffered outside the event loop (pause, stop). Optional."""

    # ------------------------------------------------------------------ input (event loop thread)
    def _accepting(self) -> bool:
        return self.enabled and not self.paused

    def _add_motion(self, dx: int, dy: int, wheel: int = 0) -> None:
        if not (dx or dy or wheel) or not self._accepting():
            return
        self._dx += dx
        self._dy += dy
        self._wheel += wheel
        self._dirty = True

    def _set_button(self, bit: int, down: bool) -> None:
        if not self._accepting():
            return
        if down:
            self._buttons |= bit
            self._clicks |= bit
        else:
            self._buttons &= ~bit
        self._dirty = True

    def _input_done(self, immediate: bool) -> None:
        """After a batch of input: button changes go out at once, motion at most ``hz`` times a second."""
        if not self._dirty:
            return
        if immediate:
            self._flush_now()
        else:
            self._schedule_flush()

    # ------------------------------------------------------------------ UDP socket
    def _open_socket(self) -> None:
        if self._sock is not None:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError as e:
            logger.debug("SO_BROADCAST failed on mouse UDP socket: %s", e)
        try:
            # Mark low-delay DSCP/TOS for snappy WiFi WMM voice/video scheduling
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, 0x10)
        except OSError:
            pass
        sock.bind(("0.0.0.0", 0))
        self._sock = sock
        if self._loop is not None:
            self._recv_task = self._loop.create_task(self._recv_loop(sock))

    def _close_socket(self) -> None:
        if self._recv_task is not None:
            self._recv_task.cancel()
            self._recv_task = None
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    async def _recv_loop(self, sock: socket.socket) -> None:
        loop = asyncio.get_running_loop()
        while self._sock is sock:
            try:
                data, addr = await loop.sock_recvfrom(sock, 64)
            except asyncio.CancelledError:
                raise
            except ConnectionResetError:
                # Windows: an ICMP port-unreachable for an earlier sendto (e.g. the localhost copy with nothing
                # listening) surfaces as WSAECONNRESET on the next receive. The socket is still fine.
                continue
            except OSError:
                if self._sock is not sock:
                    return
                await asyncio.sleep(0.2)
                continue
            self._on_datagram(data, addr)

    def _on_datagram(self, data: bytes, addr: Any) -> None:
        if not data.startswith(b"BPONG"):
            return
        ip = addr[0]
        if ip == "127.0.0.1":
            return
        is_new = ip not in self._peers
        self._peers[ip] = time.monotonic()
        if is_new:
            logger.info("Discovered Lumitron unicast peer: %s:%d", ip, self.cfg.udp_port)

    # ------------------------------------------------------------------ peers
    def set_scope(self, scope: Callable[[], set[str]] | None) -> None:
        self._scope = scope

    def _scoped(self) -> set[str] | None:
        if self._scope is None:
            return None
        try:
            return set(self._scope())
        except Exception as e:  # noqa: BLE001 - a failing scope sends nowhere rather than everywhere
            logger.debug("Mouse scope failed: %s", e)
            return set()

    def _prune_stale_peers(self) -> None:
        now = time.monotonic()
        stale = [ip for ip, ts in self._peers.items() if (now - ts) > PEER_TTL_S]
        for ip in stale:
            self._peers.pop(ip, None)
            logger.info("Lumitron peer expired: %s", ip)

    def _probe_peers(self, force: bool = False) -> None:
        """Send tiny unicast BPING probes to LAN neighbours so a stateful firewall lets BPONG back."""
        if self._sock is None or not self.enabled or self.paused or self._scope is not None:
            return  # scoped: the controller already found (and verified) the panel
        now = time.monotonic()
        if not force and (now - self._last_probe_ts) < 1.2:
            return
        self._last_probe_ts = now
        self._prune_stale_peers()

        port = int(self.cfg.udp_port)
        try:
            candidates: set[str] = set(self._neighbour_ips())
        except Exception as e:  # noqa: BLE001 - discovery hints are best effort
            logger.debug("LAN neighbour lookup failed: %s", e)
            candidates = set()
        target = (self.cfg.target_host or "").strip()
        if target and not _is_broadcast_or_auto(target):
            candidates.add(target)

        for ip in candidates:
            try:
                self._sock.sendto(b"BPING\n", (ip, port))
            except OSError:
                pass

        # No panel known yet in auto/broadcast mode: a paced /24 unicast sweep finds freshly booted panels that are
        # not in the neighbour cache yet (unicast so the firewall permits BPONG back).
        if (
            not self._peers
            and _is_broadcast_or_auto(target)
            and (now - self._last_sweep_ts) >= 6.0
            and (self._sweep_task is None or self._sweep_task.done())
        ):
            self._last_sweep_ts = now
            self._sweep_task = asyncio.create_task(self._subnet_sweep(candidates))

    async def _subnet_sweep(self, already_probed: set[str]) -> None:
        port = int(self.cfg.udp_port)

        def _send(ip: str) -> None:
            if self._sock is not None:
                self._sock.sendto(b"BPING\n", (ip, port))

        await paced_sweep(
            _send,
            skip=already_probed,
            should_stop=lambda: not self.enabled or self.paused or self._sock is None or bool(self._peers),
        )

    # ------------------------------------------------------------------ flushing
    def _clear_pending(self) -> None:
        self._dx = 0
        self._dy = 0
        self._wheel = 0
        self._clicks = 0
        self._dirty = False

    def _schedule_flush(self) -> None:
        if self._flush_handle is not None or self._loop is None:
            return
        hz = max(5, min(120, int(self.cfg.hz)))
        interval = 1.0 / hz
        elapsed = time.monotonic() - self._last_flush_ts
        delay = 0.0 if elapsed >= interval else (interval - elapsed)
        if delay <= 0.001:
            self._flush_now()
        else:
            self._flush_handle = self._loop.call_later(delay, self._on_flush_timer)

    def _on_flush_timer(self) -> None:
        self._flush_handle = None
        if self._dirty:
            self._flush_now()

    def _flush_now(self) -> None:
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None

        if not self._dirty or self.paused or not self.enabled or self._sock is None:
            self._clear_pending()
            return

        packet = f"M {self._dx} {self._dy} {self._wheel} {self._buttons} {self._clicks}\n".encode("ascii")
        self._clear_pending()
        self._last_flush_ts = time.monotonic()

        port = int(self.cfg.udp_port)
        target = (self.cfg.target_host or "").strip()

        # Prefer direct unicast targets (2-6ms WiFi RTT) over broadcast (100-300ms DTIM lag)
        scoped = self._scoped()
        unicast_targets: set[str] = set(self._peers.keys()) if scoped is None else scoped
        if target and not _is_broadcast_or_auto(target):
            unicast_targets.add(target)

        if unicast_targets:
            for ip in unicast_targets:
                try:
                    self._sock.sendto(packet, (ip, port))
                    self._packets_sent += 1
                except OSError as e:
                    logger.debug("UDP unicast to %s:%d failed: %s", ip, port, e)
        elif scoped is None:
            # No peer discovered yet; trigger a fast unicast LAN probe
            self._probe_peers(force=False)

        if self.cfg.send_localhost and "127.0.0.1" not in unicast_targets:
            try:
                self._sock.sendto(packet, ("127.0.0.1", port))
            except OSError:
                pass

    # ------------------------------------------------------------------ background loops
    async def _rescan_loop(self) -> None:
        try:
            while self.enabled:
                await asyncio.sleep(PROBE_INTERVAL_S)
                if self.enabled:
                    await self._inputs_attach()
                    self._probe_peers(force=True)
        except asyncio.CancelledError:
            pass

    async def _keepalive_loop(self) -> None:
        """Send an empty `M 0 0 0 <buttons> 0` packet when the mouse has been still for KEEPALIVE_S, so the
        Lumitron mouse scene keeps PC control instead of switching to its offline bounce animation (it does that
        after ~3 s without packets)."""
        try:
            while self.enabled:
                await asyncio.sleep(KEEPALIVE_S)
                if not self.enabled or self.paused or self._sock is None:
                    continue
                if time.monotonic() - self._last_flush_ts >= KEEPALIVE_S:
                    self._dirty = True
                    self._flush_now()
        except asyncio.CancelledError:
            pass

    # ------------------------------------------------------------------ PointerTracker
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if not self.enabled:
            return
        self._open_socket()
        await self._inputs_attach()
        self._probe_peers(force=True)
        if self._rescan_task is None or self._rescan_task.done():
            self._rescan_task = asyncio.create_task(self._rescan_loop())
        if self._keepalive_task is None or self._keepalive_task.done():
            self._keepalive_task = asyncio.create_task(self._keepalive_loop())
        logger.info(
            "Mouse UDP tracker started (target=%s:%d, hz=%d, devices=%d%s)",
            self.cfg.target_host,
            self.cfg.udp_port,
            self.cfg.hz,
            self._inputs_count(),
            ", permission_denied" if self.permission_denied else "",
        )

    async def stop(self) -> None:
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        for name in ("_rescan_task", "_keepalive_task", "_sweep_task"):
            task = getattr(self, name)
            if task is not None:
                task.cancel()
                setattr(self, name, None)
        await self._inputs_detach()
        self._inputs_reset()
        self._close_socket()
        self._peers.clear()
        self._clear_pending()
        self._buttons = 0

    async def set_enabled(self, enabled: bool) -> dict[str, Any]:
        want = bool(enabled)
        self.enabled = want
        self.cfg.enabled = want
        if want:
            await self.start()
        else:
            await self.stop()
            logger.info("Mouse UDP tracker stopped")
        return self.get_state()

    def set_paused(self, paused: bool) -> None:
        self.paused = bool(paused)
        if self.paused:
            self._inputs_reset()
            self._clear_pending()

    def get_state(self) -> dict[str, Any]:
        self._prune_stale_peers()
        count = self._inputs_count()
        scoped = self._scoped()
        return {
            "available": True,
            "enabled": self.enabled,
            "active": bool(self.enabled and not self.paused and count > 0),
            "paused": self.paused,
            "device_count": count,
            "peers": sorted(self._peers.keys() if scoped is None else scoped),
            "scoped": scoped is not None,
            "permission_denied": self.permission_denied,
            "target_host": self.cfg.target_host,
            "udp_port": self.cfg.udp_port,
            "hz": self.cfg.hz,
            "packets_sent": self._packets_sent,
            "error": self.last_error,
        }
