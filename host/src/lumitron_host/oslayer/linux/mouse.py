"""Low-drag async Linux evdev mouse tracker with unicast auto-discovery & UDP streaming."""

from __future__ import annotations

import asyncio
import glob
import logging
import os
import socket
import struct
import time
from pathlib import Path
from typing import Any

from ...config import MouseConfig
from ...discovery import is_broadcast_or_auto as _is_broadcast_or_auto
from ...discovery import paced_sweep
from .discovery import read_arp_peers as _read_arp_peers

logger = logging.getLogger("lumitron_host.mouse")

# Linux struct input_event on 64-bit platforms: timeval(sec, usec), type, code, value
_EVENT_STRUCT = struct.Struct("llHHi")
_EVENT_SIZE = _EVENT_STRUCT.size

_EV_KEY = 0x01
_EV_REL = 0x02

_REL_X = 0x00
_REL_Y = 0x01
_REL_WHEEL = 0x08

_BTN_MASKS = {
    0x110: 1 << 0,  # BTN_LEFT
    0x111: 1 << 1,  # BTN_RIGHT
    0x112: 1 << 2,  # BTN_MIDDLE
    0x113: 1 << 3,  # BTN_SIDE
    0x114: 1 << 4,  # BTN_EXTRA
}

_PEER_TTL_S = 20.0
_PROBE_INTERVAL_S = 3.0
# Idle keepalive: the Lumitron mouse scene starts its offline animation after ~3 s of silence.
KEEPALIVE_S = 1.0


def discover_mouse_devices() -> list[str]:
    """Return deduplicated /dev/input/event* paths for attached pointing devices."""
    paths: set[str] = set()

    for pattern in ("/dev/input/by-id/*-event-mouse", "/dev/input/by-path/*-event-mouse"):
        for link in glob.glob(pattern):
            real = os.path.realpath(link)
            if os.path.exists(real):
                paths.add(real)

    # Also detect Bluetooth or virtual mice via sysfs relative-axis capabilities (REL_X & REL_Y)
    for rel_file in glob.glob("/sys/class/input/event*/device/capabilities/rel"):
        try:
            raw = Path(rel_file).read_text(encoding="utf-8").strip()
            if not raw:
                continue
            low_word = int(raw.split()[-1], 16)
            if (low_word & 0x03) == 0x03:
                ev_name = Path(rel_file).parents[1].name
                dev_path = f"/dev/input/{ev_name}"
                if os.path.exists(dev_path):
                    paths.add(os.path.realpath(dev_path))
        except Exception:
            continue

    return sorted(paths)


async def wait_for_pointer_activity(min_travel: int = 12) -> bool:
    """Block until a pointing device moves (|dx|+|dy| >= min_travel counts) or a button is pressed.

    Event-driven and idle-cheap: the fds are only read when the kernel has input, and they are
    closed as soon as activity is seen (or the wait is cancelled). Returns False if no device
    could be opened.
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future[bool] = loop.create_future()
    fds: list[int] = []
    travel = 0

    def _readable(fd: int) -> None:
        nonlocal travel
        try:
            data = os.read(fd, _EVENT_SIZE * 64)
        except BlockingIOError:
            return
        except OSError:
            loop.remove_reader(fd)  # device unplugged; others keep watching
            return
        n = (len(data) // _EVENT_SIZE) * _EVENT_SIZE
        for _s, _u, ev_type, code, value in _EVENT_STRUCT.iter_unpack(data[:n]):
            if ev_type == _EV_REL and code in (_REL_X, _REL_Y):
                travel += abs(value)
            elif ev_type == _EV_KEY and code in _BTN_MASKS and value == 1:
                travel = min_travel
        if travel >= min_travel and not done.done():
            done.set_result(True)

    for path in discover_mouse_devices():
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            continue
        fds.append(fd)
        loop.add_reader(fd, _readable, fd)
    if not fds:
        return False
    try:
        return await done
    finally:
        for fd in fds:
            try:
                loop.remove_reader(fd)
            except Exception:
                pass
            try:
                os.close(fd)
            except OSError:
                pass


class MouseTracker:
    """
    Passively taps mouse evdev streams and sends coalesced unicast UDP deltas.

    Avoids 802.11 broadcast DTIM buffering (which causes 100-500ms WiFi lag) by
    auto-discovering listening Lumitron panels via lightweight unicast
    BPING -> BPONG probes to /proc/net/arp neighbors (works cleanly through ufw).
    """

    def __init__(self, cfg: MouseConfig):
        self.cfg = cfg
        self.enabled: bool = bool(cfg.enabled)
        self.paused: bool = False

        self._loop: asyncio.AbstractEventLoop | None = None
        self._sock: socket.socket | None = None
        self._fds: dict[str, int] = {}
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
            self._loop.add_reader(sock.fileno(), self._on_udp_readable)

    def _close_socket(self) -> None:
        if self._sock is not None:
            if self._loop is not None:
                try:
                    self._loop.remove_reader(self._sock.fileno())
                except Exception:
                    pass
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _on_udp_readable(self) -> None:
        if self._sock is None:
            return
        while True:
            try:
                data, addr = self._sock.recvfrom(64)
            except BlockingIOError:
                break
            except OSError:
                break
            if data.startswith(b"BPONG"):
                ip = addr[0]
                if ip != "127.0.0.1":
                    is_new = ip not in self._peers
                    self._peers[ip] = time.monotonic()
                    if is_new:
                        logger.info("Discovered Lumitron unicast peer: %s:%d", ip, self.cfg.udp_port)

    def _prune_stale_peers(self) -> None:
        now = time.monotonic()
        stale = [ip for ip, ts in self._peers.items() if (now - ts) > _PEER_TTL_S]
        for ip in stale:
            self._peers.pop(ip, None)
            logger.info("Lumitron peer expired: %s", ip)

    def _probe_peers(self, force: bool = False) -> None:
        """Send tiny unicast BPING probes to LAN neighbors so ufw conntrack lets BPONG back."""
        if self._sock is None or not self.enabled or self.paused:
            return
        now = time.monotonic()
        if not force and (now - self._last_probe_ts) < 1.2:
            return
        self._last_probe_ts = now
        self._prune_stale_peers()

        port = int(self.cfg.udp_port)
        candidates: set[str] = set(_read_arp_peers())
        target = (self.cfg.target_host or "").strip()
        if target and not _is_broadcast_or_auto(target):
            candidates.add(target)

        for ip in candidates:
            try:
                self._sock.sendto(b"BPING\n", (ip, port))
            except OSError:
                pass

        # If no Lumitron peer is known yet and we are in auto/broadcast mode,
        # run a lightweight paced /24 unicast BPING sweep to discover freshly booted panels
        # that are not in /proc/net/arp yet (unicast so ufw conntrack permits BPONG back).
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

    def _close_device(self, path: str) -> None:
        fd = self._fds.pop(path, None)
        if fd is None:
            return
        if self._loop is not None:
            try:
                self._loop.remove_reader(fd)
            except Exception:
                pass
        try:
            os.close(fd)
        except OSError:
            pass

    def _close_all_devices(self) -> None:
        for path in list(self._fds.keys()):
            self._close_device(path)

    def _scan_and_attach(self) -> None:
        if self._loop is None or not self.enabled:
            return

        discovered = discover_mouse_devices()
        discovered_set = set(discovered)

        # Drop vanished devices
        for existing in list(self._fds.keys()):
            if existing not in discovered_set:
                logger.info("Mouse device disconnected: %s", existing)
                self._close_device(existing)

        perm_errors = 0
        for path in discovered:
            if path in self._fds:
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except PermissionError:
                perm_errors += 1
                continue
            except OSError as e:
                logger.debug("Could not open mouse device %s: %s", path, e)
                continue

            self._fds[path] = fd
            self._loop.add_reader(fd, self._on_fd_readable, path, fd)
            logger.info("Attached passive mouse reader: %s", path)

        if self._fds:
            self.permission_denied = False
            self.last_error = ""
        elif perm_errors > 0:
            self.permission_denied = True
            self.last_error = "Permission denied reading /dev/input/event* (grant uaccess or input group)"
        elif not discovered:
            self.permission_denied = False
            self.last_error = "No mouse input devices found"
        else:
            self.permission_denied = False
            self.last_error = ""

    def _on_fd_readable(self, path: str, fd: int) -> None:
        try:
            data = os.read(fd, _EVENT_SIZE * 64)
        except BlockingIOError:
            return
        except OSError as e:
            logger.info("Mouse reader %s closed (%s)", path, e)
            self._close_device(path)
            return

        if not data:
            return

        if self.paused or not self.enabled:
            return

        n_complete = (len(data) // _EVENT_SIZE) * _EVENT_SIZE
        immediate_flush = False

        for _sec, _usec, ev_type, code, value in _EVENT_STRUCT.iter_unpack(data[:n_complete]):
            if ev_type == _EV_REL:
                if code == _REL_X:
                    self._dx += value
                    self._dirty = True
                elif code == _REL_Y:
                    self._dy += value
                    self._dirty = True
                elif code == _REL_WHEEL:
                    self._wheel += value
                    self._dirty = True
            elif ev_type == _EV_KEY:
                bit = _BTN_MASKS.get(code)
                if bit is not None:
                    if value == 1:
                        self._buttons |= bit
                        self._clicks |= bit
                        self._dirty = True
                        immediate_flush = True
                    elif value == 0:
                        self._buttons &= ~bit
                        self._dirty = True
                        immediate_flush = True

        if not self._dirty:
            return

        if immediate_flush:
            self._flush_now()
        else:
            self._schedule_flush()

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
            self._dx = 0
            self._dy = 0
            self._wheel = 0
            self._clicks = 0
            self._dirty = False
            return

        dx = self._dx
        dy = self._dy
        wheel = self._wheel
        buttons = self._buttons
        clicks = self._clicks

        self._dx = 0
        self._dy = 0
        self._wheel = 0
        self._clicks = 0
        self._dirty = False
        self._last_flush_ts = time.monotonic()

        packet = f"M {dx} {dy} {wheel} {buttons} {clicks}\n".encode("ascii")
        port = int(self.cfg.udp_port)
        target = (self.cfg.target_host or "").strip()

        # Prefer direct unicast targets (2-6ms WiFi RTT) over broadcast (100-300ms DTIM lag)
        unicast_targets: set[str] = set(self._peers.keys())
        if target and not _is_broadcast_or_auto(target):
            unicast_targets.add(target)

        if unicast_targets:
            for ip in unicast_targets:
                try:
                    self._sock.sendto(packet, (ip, port))
                    self._packets_sent += 1
                except OSError as e:
                    logger.debug("UDP unicast to %s:%d failed: %s", ip, port, e)
        else:
            # No peer discovered yet; trigger a fast unicast LAN probe
            self._probe_peers(force=False)

        if self.cfg.send_localhost and "127.0.0.1" not in unicast_targets:
            try:
                self._sock.sendto(packet, ("127.0.0.1", port))
            except OSError:
                pass

    async def _rescan_loop(self) -> None:
        try:
            while self.enabled:
                await asyncio.sleep(_PROBE_INTERVAL_S)
                if self.enabled:
                    self._scan_and_attach()
                    self._probe_peers(force=True)
        except asyncio.CancelledError:
            pass

    async def _keepalive_loop(self) -> None:
        """Send an empty `M 0 0 0 <buttons> 0` packet when the mouse has been still for
        KEEPALIVE_S, so the Lumitron mouse scene keeps PC control instead of switching to
        its offline bounce animation (it does that after ~3 s without packets)."""
        try:
            while self.enabled:
                await asyncio.sleep(KEEPALIVE_S)
                if not self.enabled or self.paused or self._sock is None:
                    continue
                last = getattr(self, "_last_flush_ts", 0.0) or 0.0
                if time.monotonic() - last >= KEEPALIVE_S:
                    self._dirty = True
                    self._flush_now()
        except asyncio.CancelledError:
            pass

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if not self.enabled:
            return
        self._open_socket()
        self._scan_and_attach()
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
            len(self._fds),
            ", permission_denied" if self.permission_denied else "",
        )

    async def stop(self) -> None:
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        if self._rescan_task is not None:
            self._rescan_task.cancel()
            self._rescan_task = None
        if self._keepalive_task is not None:
            self._keepalive_task.cancel()
            self._keepalive_task = None
        if self._sweep_task is not None:
            self._sweep_task.cancel()
            self._sweep_task = None
        self._close_all_devices()
        self._close_socket()
        self._peers.clear()
        self._dx = 0
        self._dy = 0
        self._wheel = 0
        self._buttons = 0
        self._clicks = 0
        self._dirty = False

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
            self._dx = 0
            self._dy = 0
            self._wheel = 0
            self._clicks = 0
            self._dirty = False

    def get_state(self) -> dict[str, Any]:
        self._prune_stale_peers()
        return {
            "available": True,
            "enabled": self.enabled,
            "active": bool(self.enabled and not self.paused and len(self._fds) > 0),
            "paused": self.paused,
            "device_count": len(self._fds),
            "peers": sorted(self._peers.keys()),
            "permission_denied": self.permission_denied,
            "target_host": self.cfg.target_host,
            "udp_port": self.cfg.udp_port,
            "hz": self.cfg.hz,
            "packets_sent": self._packets_sent,
            "error": self.last_error,
        }
