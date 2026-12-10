"""Zero-dependency async Wayland ext_idle_notifier_v1 client for KDE/KWin."""

from __future__ import annotations

import asyncio
import logging
import os
import struct
from collections.abc import Awaitable, Callable

logger = logging.getLogger("lumitron_host.wayland_idle")


def _wl_string(s: str) -> bytes:
    raw = s.encode("utf-8") + b"\x00"
    pad = (-len(raw)) % 4
    return struct.pack("<I", len(raw)) + raw + (b"\x00" * pad)


def _wl_msg(obj_id: int, opcode: int, payload: bytes = b"") -> bytes:
    size = 8 + len(payload)
    return struct.pack("<II", obj_id, (size << 16) | opcode) + payload


class WaylandIdleMonitor:
    """Watches KWin's ext_idle_notifier_v1 for instant, inhibitor-aware idle/resume events."""

    supported = True

    def __init__(
        self,
        timeout_ms: int,
        on_idle: Callable[[], Awaitable[None]],
        on_resume: Callable[[], Awaitable[None]],
    ):
        self.timeout_ms = max(1000, int(timeout_ms))
        self.on_idle = on_idle
        self.on_resume = on_resume
        self._stop = asyncio.Event()
        self._writer: asyncio.StreamWriter | None = None

    def stop(self) -> None:
        self._stop.set()
        if self._writer:
            try:
                self._writer.close()
            except Exception:
                pass

    def _socket_path(self) -> str:
        runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        display = os.environ.get("WAYLAND_DISPLAY", "wayland-0")
        return os.path.join(runtime, display)

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                await self._run_once()
            except asyncio.CancelledError:
                return
            except Exception as e:
                if self._stop.is_set():
                    return
                logger.warning("Wayland idle monitor disconnected (%s); retrying in 5s", e)
                await asyncio.sleep(5.0)

    async def _run_once(self) -> None:
        sock_path = self._socket_path()
        reader, writer = await asyncio.open_unix_connection(sock_path)
        self._writer = writer

        # Object IDs:
        # 1 = wl_display
        # 2 = wl_registry
        # 3 = wl_callback (initial sync)
        # 4 = wl_seat
        # 5 = ext_idle_notifier_v1
        # 6 = ext_idle_notification_v1
        writer.write(_wl_msg(1, 1, struct.pack("<I", 2)))  # wl_display.get_registry(2)
        writer.write(_wl_msg(1, 0, struct.pack("<I", 3)))  # wl_display.sync(3)
        await writer.drain()

        seat_global: tuple[int, int] | None = None
        idle_global: tuple[int, int] | None = None
        bound = False

        try:
            while not self._stop.is_set():
                header = await reader.readexactly(8)
                obj_id, size_op = struct.unpack("<II", header)
                size = size_op >> 16
                opcode = size_op & 0xFFFF
                payload = await reader.readexactly(size - 8) if size > 8 else b""

                if obj_id == 2 and opcode == 0:  # wl_registry.global
                    name, slen = struct.unpack_from("<II", payload, 0)
                    iface = payload[8 : 8 + slen - 1].decode("utf-8", errors="ignore")
                    ver_off = 8 + ((slen + 3) & ~3)
                    ver = struct.unpack_from("<I", payload, ver_off)[0]
                    if iface == "wl_seat" and seat_global is None:
                        seat_global = (name, min(ver, 1))
                    elif iface == "ext_idle_notifier_v1" and idle_global is None:
                        idle_global = (name, min(ver, 1))

                elif obj_id == 3 and opcode == 0 and not bound:  # wl_callback.done
                    if not seat_global or not idle_global:
                        raise RuntimeError("Compositor missing wl_seat or ext_idle_notifier_v1")

                    # Bind wl_seat -> 4
                    writer.write(
                        _wl_msg(
                            2,
                            0,
                            struct.pack("<I", seat_global[0])
                            + _wl_string("wl_seat")
                            + struct.pack("<II", seat_global[1], 4),
                        )
                    )
                    # Bind ext_idle_notifier_v1 -> 5
                    writer.write(
                        _wl_msg(
                            2,
                            0,
                            struct.pack("<I", idle_global[0])
                            + _wl_string("ext_idle_notifier_v1")
                            + struct.pack("<II", idle_global[1], 5),
                        )
                    )
                    # ext_idle_notifier_v1.get_idle_notification(opcode=1, id=6, timeout_ms, seat=4)
                    writer.write(_wl_msg(5, 1, struct.pack("<III", 6, self.timeout_ms, 4)))
                    await writer.drain()
                    bound = True
                    logger.info("Wayland ext_idle_notifier_v1 active (timeout=%dms)", self.timeout_ms)

                elif obj_id == 6 and opcode == 0:  # ext_idle_notification_v1.idled
                    logger.debug("Wayland idle event received")
                    asyncio.create_task(self.on_idle())

                elif obj_id == 6 and opcode == 1:  # ext_idle_notification_v1.resumed
                    logger.debug("Wayland resume event received")
                    asyncio.create_task(self.on_resume())

                elif obj_id == 1 and opcode == 0:  # wl_display.error
                    target_id, code, slen = struct.unpack_from("<III", payload, 0)
                    err_msg = payload[12 : 12 + slen - 1].decode("utf-8", errors="ignore")
                    raise RuntimeError(f"Wayland protocol error on obj {target_id} (code {code}): {err_msg}")
        finally:
            self._writer = None
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
