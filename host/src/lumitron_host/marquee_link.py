"""Send-only UDP streamer for the Lumitron ``marquee`` scene (UDP 5011, "marquee stream v1").

Wire format (ASCII, newline-terminated, <= 1200 bytes per datagram):

    Q 1 <set_id> <part> <parts>\\n
    <kind> <prio> <ttl_s> <text>\\n      (0..N item lines)

``parts == 0`` (with ``part == 0`` and no item lines) clears all feed items on the panel.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from .marquee_feeds import (
    ITEM_TEXT_MAX_BYTES,
    MAX_WIRE_ITEMS,
    MarqueeFeedManager,
    MarqueeItem,
    compute_set_id,
)

if TYPE_CHECKING:
    from .config import MarqueeConfig

logger = logging.getLogger("lumitron_host.marquee_link")

MARQUEE_LINK_PORT = 5011
STREAM_VERSION = 1
MAX_DATAGRAM_BYTES = 1200
MAX_PARTS = 8
PART_PACE_S = 0.020       # 20 ms between parts of a multi-part set
RESEND_INTERVAL_S = 20.0  # re-send full set every 20 s
POLL_INTERVAL_S = 1.0     # loop wakeup when idle

# Default scene params from spec section 4 (used when absent from lumitron.json).
DEFAULT_MARQUEE_PARAMS: dict[str, Any] = {
    "weather": True,
    "location": "",
    "units": "auto",
    "news": "off",
    "feed_url": "",
}


def _default_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    return sock


def _clamp_set_id(set_id: int) -> int:
    sid = int(set_id) & 0xFFFF
    return sid if sid != 0 else 1


def _sanitize_ascii_text(text: str, max_bytes: int = ITEM_TEXT_MAX_BYTES) -> str:
    clean = "".join(ch for ch in str(text or "") if 0x20 <= ord(ch) <= 0x7E)
    raw = clean.encode("ascii")
    if len(raw) > max_bytes:
        raw = raw[:max_bytes]
    return raw.decode("ascii").rstrip()


def format_item_line(item: MarqueeItem) -> bytes | None:
    """Format one ``MarqueeItem`` into ``<kind> <prio> <ttl_s> <text>\\n``, or None if invalid."""
    kind = str(item.kind or "")
    if len(kind) != 1 or not ("a" <= kind <= "z"):
        return None
    prio = max(0, min(9, int(item.prio)))
    ttl_s = max(1, min(86400, int(item.ttl_s)))
    text = _sanitize_ascii_text(item.text, ITEM_TEXT_MAX_BYTES)
    if not text:
        return None
    return f"{kind} {prio} {ttl_s} {text}\n".encode("ascii")


def build_clear_datagram(set_id: int = 1) -> bytes:
    """Build a ``Q 1 <set_id> 0 0\\n`` clear datagram."""
    sid = _clamp_set_id(set_id)
    return f"Q {STREAM_VERSION} {sid} 0 0\n".encode("ascii")


def build_datagrams(
    items: list[MarqueeItem],
    *,
    set_id: int | None = None,
) -> tuple[int, list[bytes]]:
    """Pack ``items`` into <= 1200-byte ASCII datagrams (max 8 parts).

    Returns ``(set_id, [datagram, ...])``. An empty item list produces a single clear
    datagram (``parts == 0``).
    """
    lines: list[bytes] = []
    valid_items: list[MarqueeItem] = []
    for it in items:
        line = format_item_line(it)
        if line is not None:
            lines.append(line)
            valid_items.append(it)
            if len(valid_items) >= MAX_WIRE_ITEMS:
                break

    if not lines:
        sid = _clamp_set_id(set_id if set_id is not None else compute_set_id([]))
        return sid, [build_clear_datagram(sid)]

    sid = _clamp_set_id(set_id if set_id is not None else compute_set_id(valid_items))
    # Reserve worst-case header length for Q 1 65535 7 8\n.
    header_budget = len(f"Q {STREAM_VERSION} 65535 {MAX_PARTS - 1} {MAX_PARTS}\n")
    payload_budget = MAX_DATAGRAM_BYTES - header_budget

    chunks: list[list[bytes]] = []
    cur: list[bytes] = []
    cur_len = 0
    for line in lines:
        if cur and cur_len + len(line) > payload_budget:
            if len(chunks) + 1 >= MAX_PARTS:
                break
            chunks.append(cur)
            cur = [line]
            cur_len = len(line)
        else:
            if len(line) > payload_budget:
                continue
            cur.append(line)
            cur_len += len(line)
    if cur and len(chunks) < MAX_PARTS:
        chunks.append(cur)

    if not chunks:
        return sid, [build_clear_datagram(sid)]

    parts = len(chunks)
    datagrams: list[bytes] = []
    for part, chunk in enumerate(chunks):
        header = f"Q {STREAM_VERSION} {sid} {part} {parts}\n".encode("ascii")
        pkt = header + b"".join(chunk)
        if len(pkt) > MAX_DATAGRAM_BYTES:
            raise ValueError(f"marquee datagram exceeds {MAX_DATAGRAM_BYTES} bytes: {len(pkt)}")
        datagrams.append(pkt)
    return sid, datagrams


def normalize_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Merge ``scenes.marquee.params`` over spec section 4 defaults."""
    out = dict(DEFAULT_MARQUEE_PARAMS)
    if isinstance(raw, dict):
        for k in DEFAULT_MARQUEE_PARAMS:
            if k in raw and raw[k] is not None:
                out[k] = raw[k]
    return out


def _params_signature(params: dict[str, Any]) -> tuple[Any, ...]:
    return (
        bool(params.get("weather", True)),
        str(params.get("location") or "").strip(),
        str(params.get("units") or "auto").strip().lower(),
        str(params.get("news") or "off").strip().lower(),
        str(params.get("feed_url") or "").strip(),
    )


class MarqueeLinkSender:
    """Unicast send-only UDP streamer for the ``marquee`` scene.

    Runs only while the active scene is ``marquee`` and the session is unlocked/awake.
    Feed refreshes run in a worker thread via ``asyncio.to_thread`` so the event loop
    never blocks.
    """

    def __init__(
        self,
        feeds: MarqueeFeedManager | None = None,
        cfg: MarqueeConfig | None = None,
        *,
        port: int = MARQUEE_LINK_PORT,
        enabled: bool | None = None,
        get_params: Callable[[], dict[str, Any] | None] | None = None,
        get_scene_seq: Callable[[], int | None] | None = None,
        socket_factory: Callable[[], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], Any] = asyncio.sleep,
        resend_interval_s: float = RESEND_INTERVAL_S,
        part_pace_s: float = PART_PACE_S,
        poll_interval_s: float = POLL_INTERVAL_S,
    ) -> None:
        self.feeds = feeds or MarqueeFeedManager(clock=clock)
        self.cfg = cfg
        self.config_enabled = bool(
            cfg.enabled if enabled is None and cfg is not None else (True if enabled is None else enabled)
        )
        self.port = int(port)
        self._get_params = get_params or (lambda: {})
        self._get_scene_seq = get_scene_seq or (lambda: None)
        self._socket_factory = socket_factory or _default_socket
        self._clock = clock
        self._sleep = sleep_fn
        self._resend_interval_s = max(0.1, float(resend_interval_s))
        self._part_pace_s = max(0.0, float(part_pace_s))
        self._poll_interval_s = max(0.05, float(poll_interval_s))

        self.enabled: bool = False
        self.paused: bool = False
        self.host: str | None = None
        self.packets_sent: int = 0
        self.sets_sent: int = 0
        self.last_set_id: int | None = None
        self.last_item_count: int = 0
        self.last_error: str = ""

        self._lock = threading.Lock()
        self._sock: Any = None
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._last_send_at: float | None = None
        self._last_sent_sig: tuple[int, bool] | None = None  # (set_id, is_clear)
        self._last_scene_seq: int | None = None
        self._last_params_sig: tuple[Any, ...] | None = None

    def _current_params(self) -> dict[str, Any]:
        try:
            raw = self._get_params()
        except Exception:
            raw = {}
        return normalize_params(raw)

    def _current_scene_seq(self) -> int | None:
        try:
            seq = self._get_scene_seq()
        except Exception:
            return None
        return seq if isinstance(seq, int) else None

    def notify(self) -> None:
        """Wake the sender loop immediately (e.g. after a settings change or scene_seq bump)."""
        self._wake.set()

    def force_resend(self) -> None:
        """Force an immediate full resend on the next tick (e.g. after config push or panel reboot)."""
        self._last_send_at = None
        self._wake.set()

    async def start(self, host: str) -> None:
        """Start streaming to ``host`` (idempotent; updates target host if already running)."""
        if not self.config_enabled or not host:
            return
        host_changed = host != self.host
        was_enabled = self.enabled
        self.host = host
        self.enabled = True
        self._open_socket()
        if not was_enabled or host_changed:
            # Force an immediate full send on scene entry / host change.
            self._last_send_at = None
            self._last_sent_sig = None
        if not self.paused:
            self._start_task()
        self.notify()
        if not was_enabled:
            logger.info("Marquee link UDP sender started (target=%s:%d)", self.host, self.port)

    async def stop(self) -> None:
        """Stop streaming and close the UDP socket (idempotent)."""
        was_running = self.enabled or self._task is not None or self._sock is not None
        self.enabled = False
        self.host = None
        await self._stop_task()
        self._close_socket()
        self._last_send_at = None
        self._last_sent_sig = None
        self._last_scene_seq = None
        if was_running:
            logger.info("Marquee link UDP sender stopped")

    def set_paused(self, paused: bool) -> None:
        """Pause (stops sending & fetching while locked/suspended) or resume."""
        want = bool(paused)
        if want == self.paused:
            return
        self.paused = want
        if want:
            task, self._task = self._task, None
            if task is not None and not task.done():
                task.cancel()
        elif self.enabled and self.host and self.config_enabled:
            self._open_socket()
            self._last_send_at = None
            self._start_task()
            self.notify()

    def pause(self) -> None:
        self.set_paused(True)

    def resume(self) -> None:
        self.set_paused(False)

    def get_state(self) -> dict[str, Any]:
        params = self._current_params()
        feed_status = self.feeds.get_status(params, now=self._clock())
        return {
            "config_enabled": self.config_enabled,
            "enabled": self.enabled,
            "active": bool(self.enabled and not self.paused and self.host and self.config_enabled),
            "paused": self.paused,
            "target_host": self.host,
            "udp_port": self.port,
            "packets_sent": self.packets_sent,
            "sets_sent": self.sets_sent,
            "last_set_id": self.last_set_id,
            "item_count": self.last_item_count,
            "error": self.last_error,
            "feeds": feed_status,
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

    def _start_task(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="lumitron-marquee-link")

    async def _stop_task(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def _send_datagrams(self, datagrams: list[bytes]) -> bool:
        with self._lock:
            sock = self._sock
            host = self.host
        if sock is None or not host:
            return False
        ok = True
        for i, pkt in enumerate(datagrams):
            if i > 0 and self._part_pace_s > 0:
                await self._sleep(self._part_pace_s)
            try:
                sock.sendto(pkt, (host, self.port))
                self.packets_sent += 1
                self.last_error = ""
            except BlockingIOError:
                ok = False
            except Exception as e:
                self.last_error = str(e)
                logger.debug("Marquee UDP send to %s:%d failed: %s", host, self.port, e)
                ok = False
        return ok

    async def tick(self, *, now: float | None = None) -> bool:
        """One refresh + conditional send pass. Returns True if datagrams were sent."""
        if not self.enabled or self.paused or not self.host or not self.config_enabled:
            return False
        t = self._clock() if now is None else float(now)
        params = self._current_params()
        params_sig = _params_signature(params)
        scene_seq = self._current_scene_seq()

        params_changed = self._last_params_sig is not None and params_sig != self._last_params_sig
        seq_changed = scene_seq is not None and scene_seq != self._last_scene_seq
        self._last_params_sig = params_sig
        self._last_scene_seq = scene_seq

        await asyncio.to_thread(self.feeds.refresh, params, active=True, now=t)
        items = self.feeds.get_items(params, now=t)
        is_clear = len(items) == 0

        if is_clear:
            # Use a fresh set_id different from the last non-clear set so the panel clears immediately.
            if self._last_sent_sig is not None and not self._last_sent_sig[1]:
                sid = _clamp_set_id((self._last_sent_sig[0] % 65535) + 1)
            elif self._last_sent_sig is not None:
                sid = self._last_sent_sig[0]
            else:
                sid = 1
        else:
            sid = compute_set_id(items)

        sig = (sid, is_clear)
        content_changed = sig != self._last_sent_sig
        due_resend = (
            self._last_send_at is None
            or (t - self._last_send_at) >= self._resend_interval_s
        )
        if not (content_changed or seq_changed or params_changed or due_resend):
            return False

        _, datagrams = build_datagrams(items, set_id=sid)
        sent = await self._send_datagrams(datagrams)
        if sent:
            self.sets_sent += 1
            self.last_set_id = sid
            self.last_item_count = len(items)
            self._last_sent_sig = sig
            self._last_send_at = t
        return sent

    async def _run_loop(self) -> None:
        while self.enabled and not self.paused and self.config_enabled:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.last_error = str(e)
                logger.warning("Marquee link loop error: %s", e)

            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self._poll_interval_s)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                raise
