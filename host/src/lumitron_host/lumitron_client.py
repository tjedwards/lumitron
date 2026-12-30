"""Lumitron wire protocol: async UDP 5007 / TCP 5008 client (no daemon state)."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from dataclasses import dataclass
from typing import Any, Callable

from .discovery import paced_sweep

logger = logging.getLogger("lumitron_host.lumitron")

UDP_PORT = 5007
TCP_PORT = 5008
# protocol/PROTOCOL.md: the panel reports `proto` in BPONG and `v` in every reply. The host
# accepts N and N-1, and learns N+1 one release before any firmware emits it (add N+1 here
# only once PROTOCOL.md defines it).
SUPPORTED_PROTOS = (1,)


class LumitronError(Exception):
    pass


class LumitronSuspended(LumitronError):
    """TCP work refused or cancelled because the system is suspending."""


@dataclass(frozen=True)
class Pong:
    cols: int
    rows: int
    boot_id: int
    device_id: str
    proto: int


def parse_pong(data: bytes) -> Pong | None:
    """Parse ``BPONG C <cols> <rows> <boot_id> <device_id> <proto>``."""
    if not data.startswith(b"BPONG C"):
        return None
    parts = data.decode("ascii", errors="replace").split()
    if len(parts) < 7:
        return None
    try:
        return Pong(int(parts[2]), int(parts[3]), int(parts[4]), parts[5], int(parts[6]))
    except ValueError:
        return None


class _UdpProto(asyncio.DatagramProtocol):
    def __init__(self, client: LumitronClient):
        self.client = client

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.client._on_datagram(data, addr)

    def error_received(self, exc: Exception) -> None:
        logger.debug("lumitron UDP error: %s", exc)


class LumitronClient:
    """Async UDP 5007 / TCP 5008 client (one UDP socket, replies matched by id)."""

    def __init__(self, token: str = "", udp_port: int = UDP_PORT, tcp_port: int = TCP_PORT):
        self.token = token
        self.udp_port = udp_port
        self.tcp_port = tcp_port
        self.on_pong: Callable[[str, Pong], None] | None = None
        self._transport: asyncio.DatagramTransport | None = None
        self._waiters: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next_id = random.randrange(1, 1 << 30)

    async def open(self) -> None:
        if self._transport is not None:
            return
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(  # type: ignore[assignment]
            lambda: _UdpProto(self), local_addr=("0.0.0.0", 0)
        )

    def close(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None
        for fut in self._waiters.values():
            if not fut.done():
                fut.set_exception(LumitronError("client closed"))
        self._waiters.clear()

    async def __aenter__(self) -> LumitronClient:
        await self.open()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self.close()

    def _on_datagram(self, data: bytes, addr: tuple[str, int]) -> None:
        if data.startswith(b"BPONG"):
            pong = parse_pong(data)
            if pong is not None and self.on_pong is not None:
                self.on_pong(addr[0], pong)
            return
        try:
            reply = json.loads(data)
        except ValueError:
            return
        rid = reply.get("id") if isinstance(reply, dict) else None
        if isinstance(rid, int) and (fut := self._waiters.get(rid)) is not None and not fut.done():
            fut.set_result(reply)

    def ping(self, ip: str) -> None:
        if self._transport is not None:
            try:
                self._transport.sendto(b"BPING\n", (ip, self.udp_port))
            except OSError:
                pass

    async def request(
        self, host: str, cmd: str, timeout: float = 0.4, tries: int = 3, **args: Any
    ) -> dict[str, Any]:
        """Send one UDP command and wait for its reply, resending on timeout."""
        if self._transport is None:
            raise LumitronError("client not open")
        rid = self._next_id
        self._next_id = (self._next_id + 1) & 0x3FFFFFFF or 1
        obj: dict[str, Any] = {"id": rid, "cmd": cmd, **args}
        if self.token:
            obj["token"] = self.token
        data = json.dumps(obj).encode("utf-8")
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._waiters[rid] = fut
        try:
            for _ in range(max(1, tries)):
                if fut.done():
                    return fut.result()
                if self._transport is None:
                    raise LumitronError("client closed")
                try:
                    self._transport.sendto(data, (host, self.udp_port))
                except OSError as e:
                    raise LumitronError(f"send to {host} failed: {e}") from e
                try:
                    return await asyncio.wait_for(asyncio.shield(fut), timeout)
                except asyncio.TimeoutError:
                    continue
            raise LumitronError(f"no reply from {host}:{self.udp_port}")
        finally:
            self._waiters.pop(rid, None)
            if fut.done() and not fut.cancelled():
                fut.exception()
            elif not fut.done():
                fut.cancel()

    async def discover(self, candidates: list[str], sweep: bool = True, wait_s: float = 1.5) -> dict[str, Pong]:
        found: dict[str, Pong] = {}
        prev = self.on_pong

        def _got(ip: str, pong: Pong) -> None:
            found[ip] = pong
            if prev is not None:
                prev(ip, pong)

        self.on_pong = _got
        try:
            for ip in candidates:
                self.ping(ip)
            if sweep:
                await paced_sweep(self.ping, skip=candidates)
            await asyncio.sleep(wait_s)
        finally:
            self.on_pong = prev
        return found

    async def tcp_command(
        self, host: str, cmd: str, body: bytes | None = None, timeout: float = 5.0, limit: int = 1 << 18,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """One TCP 5008 exchange: JSON header line (+ optional body) -> one JSON reply line.
        `extra`: more header keys (e.g. `fmt` for show_picture)."""
        hdr: dict[str, Any] = {"cmd": cmd, **(extra or {})}
        if body is not None:
            hdr["len"] = len(body)
        if self.token:
            hdr["token"] = self.token
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, self.tcp_port, limit=limit), timeout
        )
        try:
            writer.write(json.dumps(hdr).encode("utf-8") + b"\n" + (body or b""))
            try:
                await asyncio.wait_for(writer.drain(), timeout)
            except (ConnectionError, OSError):
                pass  # panel may reject early (token/size) and close: still read its reply
            line = await asyncio.wait_for(reader.readline(), timeout)
        finally:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 1.0)
            except Exception:
                pass
        if not line:
            raise LumitronError(f"no reply to {cmd}")
        reply = json.loads(line)
        if not isinstance(reply, dict):
            raise LumitronError(f"bad reply to {cmd}")
        return reply

    async def push_config(self, host: str, body: bytes, timeout: float = 5.0) -> dict[str, Any]:
        return await self.tcp_command(host, "put_config", body, timeout)

    async def get_config(self, host: str, timeout: float = 5.0) -> dict[str, Any]:
        return await self.tcp_command(host, "get_config", None, timeout)

    async def scenes(self, host: str, timeout: float = 5.0) -> dict[str, Any]:
        return await self.tcp_command(host, "scenes", None, timeout)

    async def check_config(self, host: str, body: bytes, timeout: float = 5.0) -> dict[str, Any]:
        return await self.tcp_command(host, "check_config", body, timeout)

    async def update(self, host: str, action: str, timeout: float = 5.0, **extra: Any) -> dict[str, Any]:
        return await self.tcp_command(host, "update", None, timeout, extra={"action": action, **extra})
