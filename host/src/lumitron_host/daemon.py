"""Lumitron PC companion daemon: LED panel, KDE Plasma (Wayland) desktop HUD and optional LG webOS TV."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import oslayer

REOPEN_WINDOW_S = 120.0   # a "reopen the Manager" marker older than this (a crash mid-restart) is ignored
SYSTEMD_UNIT = "lumitron.service"   # the Linux user unit (cli.SERVICE_NAME); tray "Restart Lumitron" restarts it
from .audio_sinks import merge_sinks_with_config
from .lumitron import LumitronController, LumitronSuspended, Inputs
from .lumitron_rules import LOCK_IDLE_PRESENCE
from .lumitron_config import ConfigUnreadable
from .config import AppConfig, CornerConfig, corner_choice
from . import imagefile as img
from . import image_ops
from .recent import RecentStore, clamp_keep, default_save_dir, is_valid_id
from . import ui
from .oslayer.base import DelayLock, DisplayStateEvents, IdleMonitor, KeepAwake, PowerEvents, ScreenLockMonitor
from .audio_link import AudioLinkSender
from .marquee_link import MarqueeLinkSender
from .screen import ScreenMirror
from .telemetry_udp import TelemetrySender
from .displays import Capability, create_display
from .displays.ddc_dimmer import wrap_dimmer
from .displays.lg_webos import (
    WebOSClient,
    normalize_app_id_to_input,
    normalize_input_to_app_id,
    tv_power_going_down,
)
from .updates import HostUpdateSource, PanelUpdateSource, UpdateNotifier, panel_update_view

logger = logging.getLogger("lumitron_host.daemon")

MAX_HTTP_BODY = 65536
# host_update status when [updates] check_host = false: Settings shows the reason instead of a bare "off"
_HOST_UPDATES_OFF = {"enabled": False, "off": True, "disabled": "turned off in Settings"}
LUMITRON_UI_QML = Path(__file__).resolve().parent / "lumitron_manager.qml"
LUMITRON_UI_UNIT = "lumitron-ui"
LUMITRON_UI_CAPTION = "Lumitron"
HTTP_STATUS = {
    200: "200 OK", 202: "202 Accepted", 400: "400 Bad Request", 403: "403 Forbidden",
    404: "404 Not Found", 405: "405 Method Not Allowed",
    409: "409 Conflict", 413: "413 Payload Too Large", 422: "422 Unprocessable Entity",
    500: "500 Internal Server Error", 502: "502 Bad Gateway", 503: "503 Service Unavailable",
}

# Routes that change state even on GET (HUD, KWin script, CLI alert).
_SIDE_EFFECT_GET_PATHS = frozenset({
    "/park", "/unpark", "/corner-standby", "/popup-hold", "/preview-dim",
    "/tv/volume", "/tv/mute", "/tv/standby",
    "/audio/select", "/audio/mute", "/audio/config",
    "/alert",
})
# /config query parameters that mutate settings or display brightness.
_CONFIG_WRITE_KEYS = frozenset({
    "dim_percent", "normal_brightness", "idle_screen_off_s", "keep_awake", "corner", "screen_dismiss_hud",
})
# Routes guarded with X-Lumitron + no Origin on EVERY method (including GET, which exposes local file:// URLs).
_CSRF_ALL_METHODS_PATHS = frozenset({
    "/lumitron/recent", "/lumitron/recent/grab",
    "/lumitron/images/open", "/lumitron/images/save", "/lumitron/images/copy",
    "/lumitron/phone-qr",
    "/lumitron/display",
})
REVEAL_HOLD_S = 3.0
REVEAL_POLL_TIMEOUT_S = 6.0


def _is_state_changing_request(method: str, path: str, query: dict[str, list[str]]) -> bool:
    """True for every non-GET/HEAD request, and for GET/HEAD requests that carry side effects."""
    if method not in ("GET", "HEAD"):
        return True
    if path in _SIDE_EFFECT_GET_PATHS:
        return True
    if path == "/config":
        return any(k in query for k in _CONFIG_WRITE_KEYS)
    if path in ("/bluetooth", "/mouse"):
        return "enabled" in query
    if path in ("/screen", "/lumitron"):
        return bool(query.get("action", [""])[0])
    return False


def _csrf_problem(method: str, path: str, query: dict[str, list[str]], headers: dict[str, str]) -> str | None:
    """Reject cross-site writes on the loopback HTTP server.

    Browsers always attach ``Origin`` on cross-origin writes and cannot attach the custom
    ``X-Lumitron`` header without a CORS preflight (which this server never grants). Local clients
    (QML XMLHttpRequest, Python urllib, PowerShell) send ``X-Lumitron`` and do not send ``Origin``.
    Read-only GET/HEAD routes stay open.
    """
    if not _is_state_changing_request(method, path, query) and path not in _CSRF_ALL_METHODS_PATHS:
        return None
    if "origin" in headers:
        return "cross-origin requests are not allowed"
    if not headers.get("x-lumitron", "").strip():
        return "X-Lumitron header required"
    return None

async def wait_for_pointer_activity(min_travel: int = 12) -> bool:
    """Block until the pointer moves / clicks (False at once if no pointer can be read)."""
    return await oslayer.current().wait_for_pointer_activity(min_travel)


def _no_nan(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


async def _communicate(proc: asyncio.subprocess.Process, timeout: float) -> tuple[bytes, bytes]:
    """proc.communicate() that kills and reaps the child on timeout."""
    try:
        return await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        raise


async def _drain_stderr(proc: asyncio.subprocess.Process, label: str) -> None:
    """Keep reading a child's stderr pipe so a chatty child (qml6 warnings) never blocks on a
    full pipe buffer; the lines go to the debug log."""
    if proc.stderr is None:
        return
    # Read in chunks, not lines: readline() gives up on a line over the 64 KiB stream limit,
    # which would stop the draining while the child still runs.
    try:
        while chunk := await proc.stderr.read(65536):
            for line in chunk.decode("utf-8", errors="ignore").splitlines():
                if line.strip():
                    logger.debug("%s: %s", label, line.rstrip())
    except OSError:
        pass  # pipe closed under us when the child is killed


def _error_status(e: Exception, default: str = "500 Internal Server Error") -> str:
    """HTTP status line for a failed route: 501 when this OS doesn't support the feature."""
    return "501 Not Implemented" if isinstance(e, NotImplementedError) else default


def _for_s(data: dict[str, Any]) -> float | None:
    """``for_s`` from a JSON body: absent / null = until cleared, else seconds > 0."""
    v = data.get("for_s")
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
        raise ValueError("for_s must be a number of seconds > 0, or null (until cleared)")
    return float(v)


class LGC6Daemon:
    def __init__(self, cfg: AppConfig):
        self.cfg = cfg
        self.os = oslayer.current()
        self.power: PowerEvents | None = None
        self.lock_monitor: ScreenLockMonitor | None = None
        self.display_state: DisplayStateEvents | None = None
        self.display_off = False
        self._ui_proc: asyncio.subprocess.Process | None = None
        self._ui_lock = asyncio.Lock()
        self.notifier = self.os.notifier()
        self.display_mgr = self.os.display_dimmer(cfg.corner.dim_percent)
        self.audio_mgr = self.os.audio()
        self.bt_mgr = self.os.bluetooth()
        self.mouse_tracker = self.os.pointer_tracker(cfg.mouse)
        self.telemetry_sender = TelemetrySender(self.os.system_telemetry(), cfg.telemetry)
        self.audio_link_sender = AudioLinkSender(self.os.audio_capture(), cfg.audio_link)
        self.marquee_link_sender = MarqueeLinkSender(
            cfg=cfg.marquee,
            get_params=self._marquee_params,
            get_scene_seq=self._marquee_scene_seq,
        )
        self.screen_mirror = ScreenMirror(
            cfg.screen,
            on_select_start=self._on_screen_select_start,
            notify=self._send_desktop_notification,
            http_port=cfg.corner.http_port,
        )
        self.recent_store = RecentStore(self.os.paths.data_dir, keep=cfg.screen.recent_keep)
        self._ui_focus: dict[str, Any] = {"seq": 0, "tab": None, "scene": None, "toast": None}
        self._reveal_tasks: set[asyncio.Task[None]] = set()
        self.lumitron = LumitronController(self._lumitron_inputs)
        self.panel_updates = PanelUpdateSource(self.lumitron)
        self.update_notifier = UpdateNotifier(self.notifier)
        self.update_notifier.register_source(self.panel_updates)
        self.host_updates: HostUpdateSource | None = None
        self._set_host_updates(cfg.updates.check_host)
        self.inhibitor: KeepAwake | None = None

        self._sleep_delay: DelayLock | None = None
        self._shutdown_delay: DelayLock | None = None
        self._http_server: asyncio.AbstractServer | None = None
        self._stop_event = asyncio.Event()
        self._lock_timer_task: asyncio.Task[None] | None = None
        self._idle_monitor: IdleMonitor | None = None
        self._idle_task: asyncio.Task[None] | None = None
        self._away_idle_monitor: IdleMonitor | None = None
        self._away_idle_task: asyncio.Task[None] | None = None
        self._update_task: asyncio.Task[None] | None = None
        self._tv_conn_task: asyncio.Task[None] | None = None
        self._popup_proc: asyncio.subprocess.Process | None = None
        # The tray app's in-process HUD (ui/inproc_hud.py: show(corner, port) / hide(), thread-safe); None: a process
        self.popup_host: Any = None
        self._popup_inproc = False
        self._popup_stderr_task: asyncio.Task[None] | None = None
        self._popup_hide_task: asyncio.Task[None] | None = None
        self._tv_lock = asyncio.Lock()
        # Display backend ([display] backend); lg_webos sends over the persistent socket below.
        self._os_display_mgr = self.display_mgr
        self.display = create_display(cfg, transport=self._send_tv_request)
        # DDC/CI monitors: park/restore through the monitor's own brightness; the OS dimmer stays the fallback.
        self.display_mgr = wrap_dimmer(self.display, self._os_display_mgr)

        # Persistent WebOS connection & cached state (enables <1ms power_off before Wi-Fi drops on suspend)
        self._tv: WebOSClient | None = None
        self._pending_replies: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.current_app_id: str = ""
        self.tv_connected: bool = False
        self.tv_power_on: bool = False
        self.tv_volume: int | None = None
        self.tv_muted: bool | None = None

        # Live presence & state
        self.corner_parked = False
        self.popup_held = False
        self._popup_hold_seq = -1.0  # newest /popup-hold seq seen: a stale one arriving late is ignored
        self._unpark_pending = False
        self.screen_locked = False
        self.idle_active = False
        self.away_idle = False
        self.suspending = False
        self.parked_since: float | None = None
        self.away_since: float | None = None
        self._idle_since: float | None = None
        self.panel_off_by_daemon = False
        self.panel_off_reason: str | None = None  # "lock" | "idle" | "corner"
        self.standby_by_corner = False
        self._standby_at: float | None = None
        self._standby_watch_task: asyncio.Task[None] | None = None
        self._manual_off_watch_task: asyncio.Task[None] | None = None
        self._use_oled_black_fallback = False
        self._oled_black_active = False

    # --- Persistent WebOS Connection Loop ---

    async def _tv_connection_loop(self) -> None:
        """Maintain an open, pre-authenticated WebSocket to the LG C6 and track active input."""
        if self.display.name != "lg_webos":
            logger.info("Display backend %r: no webOS connection", self.display.name)
            return
        if not self.cfg.tv.configured:
            logger.warning("No TV configured ([tv] ip in config.toml); TV control disabled")
            return
        while not self._stop_event.is_set():
            if self.suspending:
                await asyncio.sleep(0.5)
                continue

            client = WebOSClient(self.cfg.tv, self.cfg.client_key_path)
            was_connected = False
            try:
                await client.connect(ping_interval=15.0, ping_timeout=10.0)
                self._tv = client
                self.tv_connected = True
                was_connected = True
                logger.info("Persistent webOS connection established to %s", self.cfg.tv.ip)

                fg_sub_id = await client.subscribe("ssap://com.webos.applicationManager/getForegroundAppInfo")
                vol_sub_id = await client.subscribe("ssap://audio/getVolume")
                try:
                    power_sub_id: str | None = await client.subscribe(
                        "ssap://com.webos.service.tvpower/power/getPowerState"
                    )
                except Exception as e:
                    logger.debug("Could not subscribe to webOS getPowerState: %s", e)
                    power_sub_id = None
                    self.tv_power_on = True
                    self._cancel_manual_off_wake_watch()

                while not self._stop_event.is_set() and not self.suspending:
                    msg = await client.recv_message()
                    msg_id = str(msg.get("id", ""))

                    if msg_id == fg_sub_id and msg.get("type") == "response":
                        app_id = str(msg.get("payload", {}).get("appId", ""))
                        if app_id and app_id != self.current_app_id:
                            self.current_app_id = app_id
                            logger.debug("TV foreground input updated: %s", app_id)
                        continue

                    if msg_id == vol_sub_id and msg.get("type") == "response":
                        payload = msg.get("payload", {})
                        vs = payload.get("volumeStatus") if isinstance(payload.get("volumeStatus"), dict) else payload
                        if "volume" in vs:
                            self.tv_volume = int(vs["volume"])
                        if "muteStatus" in vs:
                            self.tv_muted = bool(vs["muteStatus"])
                        elif "muted" in vs:
                            self.tv_muted = bool(vs["muted"])
                        continue

                    if power_sub_id and msg_id == power_sub_id and msg.get("type") == "response":
                        payload = msg.get("payload", {})
                        if isinstance(payload, dict):
                            self._handle_tv_power_state(payload)
                        continue

                    fut = self._pending_replies.pop(msg_id, None)
                    if fut and not fut.done():
                        if msg.get("type") == "error":
                            fut.set_exception(RuntimeError(str(msg.get("error") or msg)))
                        else:
                            fut.set_result(dict(msg.get("payload", {})))
            except asyncio.CancelledError:
                break
            except Exception as e:
                if not self._stop_event.is_set() and not self.suspending:
                    if was_connected:
                        logger.info("Persistent webOS connection closed (%s)", e)
                    else:
                        logger.debug("Persistent webOS connection dropped (%s); retrying in 5s", e)
            finally:
                self.tv_connected = False
                self.tv_power_on = False
                self._tv = None
                for fut in self._pending_replies.values():
                    if not fut.done():
                        fut.set_exception(ConnectionError("webOS connection closed"))
                self._pending_replies.clear()
                await client.close()

            if not self._stop_event.is_set():
                self._arm_manual_off_wake_watch()
                await asyncio.sleep(5.0)

    async def _send_tv_request(
        self,
        uri: str,
        payload: dict[str, Any] | None = None,
        timeout_s: float = 3.0,
        fast_only: bool = False,
    ) -> dict[str, Any]:
        """Send a command over the persistent socket (0-RTT), falling back to a fresh connection."""
        if not self.cfg.tv.configured:
            raise ConnectionError("No TV configured")
        tv = self._tv
        if tv is not None and tv.connected:
            loop = asyncio.get_running_loop()
            req_id = await tv.send_command_nowait(uri, payload)
            fut: asyncio.Future[dict[str, Any]] = loop.create_future()
            self._pending_replies[req_id] = fut
            try:
                return await asyncio.wait_for(fut, timeout=timeout_s)
            finally:
                self._pending_replies.pop(req_id, None)

        if fast_only:
            raise ConnectionError("No open persistent webOS connection")

        async with WebOSClient(self.cfg.tv, self.cfg.client_key_path) as fresh_tv:
            return await fresh_tv.request(uri, payload, timeout_s=timeout_s)

    # --- TV Helpers ---

    def _cached_input_matches(self) -> bool | None:
        """Check cached foreground input with 0ms latency. Returns None if unknown."""
        if not self.cfg.power.input_aware or not self.cfg.tv.pc_input:
            return True
        if not self.current_app_id:
            return None
        target = normalize_input_to_app_id(self.cfg.tv.pc_input)
        return self.current_app_id.lower() == target.lower()

    async def _should_affect_tv(self, fast: bool = False) -> bool:
        cached = self._cached_input_matches()
        if cached is not None:
            if not cached:
                logger.info(
                    "Skipping TV action: active input is %r (expected %r)",
                    self.current_app_id,
                    self.cfg.tv.pc_input,
                )
            return cached

        if fast or not self.display.has(Capability.INPUT_READ):
            return True

        try:
            current = await self.display.get_input(timeout_s=2.0)
            if current:
                self.current_app_id = current
            target = normalize_input_to_app_id(self.cfg.tv.pc_input)
            matches = not target or current.lower() == target.lower()
            if not matches:
                logger.info("Skipping TV action: active input is %r (expected %r)", current, self.cfg.tv.pc_input)
            return matches
        except Exception:
            return True

    async def _turn_panel_off(self, reason: str) -> None:
        if not self.display.has(Capability.PANEL_BLANK):
            return  # no TV: never fall back to blacking out the desktop
        async with self._tv_lock:
            if self.panel_off_by_daemon or self.suspending:
                return
            if not self._use_oled_black_fallback:
                try:
                    if not await self._should_affect_tv():
                        return
                    await self.display.panel_off()
                    self.panel_off_by_daemon = True
                    self.panel_off_reason = reason
                    self._oled_black_active = False
                    logger.info("LG C6 panel turned off via webOS (reason=%s)", reason)
                    return
                except Exception as e:
                    if "401" in str(e):
                        self._use_oled_black_fallback = True
                        logger.info(
                            "webOS turnOffScreen restricted (401 on webOS 26); using true-black OLED 0%% dimming fallback"
                        )
                    else:
                        logger.warning("webOS turnOffScreen failed (%s): %s; falling back to OLED 0%% dimming", reason, e)

            # Fallback: 0% compositor dimming = pure #000000 (every OLED pixel physically off)
            await self.display_mgr.blackout()
            self._oled_black_active = True
            self.panel_off_by_daemon = True
            self.panel_off_reason = reason
            logger.info("OLED panel blanked to 0%% true black (reason=%s)", reason)

    async def _turn_panel_on(self, reason: str) -> None:
        if not self.display.has(Capability.PANEL_BLANK):
            return
        async with self._tv_lock:
            if not self.panel_off_by_daemon:
                return
            try:
                if self._oled_black_active:
                    await self.display_mgr.restore()
                    self._oled_black_active = False
                    logger.info("OLED panel restored from 0%% true black (reason=%s)", reason)
                else:
                    await self.display.panel_on()
                    logger.info("LG C6 panel turned on via webOS (reason=%s)", reason)
            except Exception as e:
                logger.warning("Failed to turn LG C6 panel on (%s): %s", reason, e)
            finally:
                self.panel_off_by_daemon = False
                self.panel_off_reason = None

    async def _power_off_tv(self, reason: str) -> None:
        if not self.display.has(Capability.STANDBY):
            return
        async with self._tv_lock:
            try:
                if not await self._should_affect_tv(fast=True):
                    return
                # Send over persistent socket immediately (<1ms) to beat NetworkManager Wi-Fi teardown
                try:
                    await self.display.standby(timeout_s=1.5)
                except (TimeoutError, ConnectionError):
                    # TV often powers off immediately without sending an ack frame
                    pass
                self.panel_off_by_daemon = False
                self.panel_off_reason = None
                logger.info("LG C6 powered off to standby (reason=%s)", reason)
            except Exception as e:
                logger.warning("Failed to power off LG C6 (%s): %r", reason, e)

    async def _wake_tv(self, reason: str, max_wait_s: float = 20.0) -> bool:
        if not self.display.has(Capability.WAKE_WOL):
            return False
        async with self._tv_lock:
            logger.info("Waking LG C6 (reason=%s)", reason)
            ok = await self.display.wake(
                switch_input=self.cfg.power.switch_input_on_wake,
                max_wait_s=max_wait_s,
            )
            if ok:
                self.tv_power_on = True
                self.panel_off_by_daemon = False
                self.panel_off_reason = None
            return ok

    # --- Sleep / Shutdown (logind on Linux) and their delay locks ---

    @staticmethod
    def _release(lock: DelayLock | None) -> None:
        if lock is not None:
            lock.release()

    async def _acquire_sleep_delay_lock(self) -> None:
        if self._sleep_delay is None and self.power is not None:
            self._sleep_delay = await self.power.acquire_delay(
                "sleep", "Put the TV into standby and Lumitron on USB power before suspend"
            )

    def _release_sleep_delay_lock(self) -> None:
        self._release(self._sleep_delay)
        self._sleep_delay = None

    async def _acquire_shutdown_delay_lock(self) -> None:
        if self._shutdown_delay is None and self.power is not None:
            self._shutdown_delay = await self.power.acquire_delay(
                "shutdown", "Put Lumitron on USB power before shutdown"
            )

    def _release_shutdown_delay_lock(self) -> None:
        self._release(self._shutdown_delay)
        self._shutdown_delay = None

    async def _is_system_shutting_down(self) -> bool:
        if self.power is None:
            return False
        return await self.power.is_shutting_down()

    async def _shutdown_type(self) -> str | None:
        if self.power is None:
            return None
        return await self.power.shutdown_type()

    def _sync_mouse_pause(self) -> None:
        paused = self.screen_locked or self.suspending
        self.mouse_tracker.set_paused(paused)
        self.screen_mirror.set_paused(paused)
        if getattr(self, "telemetry_sender", None) is not None:
            self.telemetry_sender.set_paused(paused)
        if getattr(self, "audio_link_sender", None) is not None:
            self.audio_link_sender.set_paused(paused)
        if getattr(self, "marquee_link_sender", None) is not None:
            self.marquee_link_sender.set_paused(paused)

    def _marquee_params(self) -> dict[str, Any]:
        lum = getattr(self, "lumitron", None)
        if lum is None:
            return {}
        settings = lum.file.settings if isinstance(lum.file.settings, dict) else {}
        scenes = settings.get("scenes") if isinstance(settings.get("scenes"), dict) else {}
        # Prefer per-scene marquee overlay options, then global marquee overlay options,
        # falling back to legacy scenes.marquee.params.
        active = lum.active_scene() if hasattr(lum, "active_scene") else None
        if isinstance(active, str) and active:
            sc_ent = scenes.get(active)
            if isinstance(sc_ent, dict) and isinstance(sc_ent.get("marquee"), dict):
                return dict(sc_ent["marquee"])
        sel_ov = getattr(lum.file, "selection_overlays", None)
        if isinstance(sel_ov, dict) and isinstance(sel_ov.get("marquee"), dict):
            return dict(sel_ov["marquee"])
        entry = scenes.get("marquee")
        params = entry.get("params") if isinstance(entry, dict) else None
        return dict(params) if isinstance(params, dict) else {}

    def _marquee_scene_seq(self) -> int | None:
        lum = getattr(self, "lumitron", None)
        if lum is None or not isinstance(lum.panel, dict):
            return None
        seq = lum.panel.get("scene_seq")
        return seq if isinstance(seq, int) else None

    async def _set_telemetry_streaming(self, want: bool) -> None:
        """Lumitron active scene entered / left a telemetry scene (e.g. ``lava``)."""
        sender = getattr(self, "telemetry_sender", None)
        if sender is None:
            return
        if not want:
            await sender.stop()
            return
        if not self.cfg.telemetry.enabled:
            return
        if not self.os.caps.telemetry:
            if not getattr(self, "_telemetry_unsupported_logged", False):
                logger.info("System telemetry is not supported on %s; skipping", self.os.name)
                self._telemetry_unsupported_logged = True
            return
        host = self.lumitron.host
        if not host:
            return
        sender.set_paused(self.screen_locked or self.suspending)
        await sender.start(host)

    async def _set_audio_streaming(self, want: bool) -> None:
        """Lumitron active scene entered / left an audio-link scene (e.g. ``aurora``)."""
        sender = getattr(self, "audio_link_sender", None)
        if sender is None:
            return
        if not want:
            await sender.stop()
            return
        if not self.cfg.audio_link.enabled:
            return
        if not self.os.caps.audio_capture:
            if not getattr(self, "_audio_link_unsupported_logged", False):
                logger.info("Audio capture is not supported on %s; skipping", self.os.name)
                self._audio_link_unsupported_logged = True
            return
        host = self.lumitron.host
        if not host:
            return
        sender.set_paused(self.screen_locked or self.suspending)
        await sender.start(host)

    async def _set_marquee_streaming(self, want: bool) -> None:
        """Lumitron active scene entered / left a marquee scene (e.g. ``marquee``)."""
        sender = getattr(self, "marquee_link_sender", None)
        if sender is None:
            return
        if not want:
            await sender.stop()
            return
        if not self.cfg.marquee.enabled:
            return
        host = self.lumitron.host
        if not host:
            return
        sender.set_paused(self.screen_locked or self.suspending)
        await sender.start(host)

    async def _set_mouse_streaming(self, want: bool) -> None:
        """Lumitron selection changed to / away from the mouse scene.
        Not saved to config.toml: the selection (lumitron.json) is the persisted state."""
        if want and not self.os.caps.pointer:  # else NotImplementedError on every controller tick
            if not getattr(self, "_mouse_unsupported_logged", False):
                logger.info("Mouse streaming is not supported on %s; skipping", self.os.name)
                self._mouse_unsupported_logged = True
            return
        # Only the panel this PC is paired with: other PCs' panels in the mouse scene answer the same BPING.
        self.mouse_tracker.set_scope(self._mouse_scope if want else None)
        await self.mouse_tracker.set_enabled(want)

    def _screen_scope(self) -> set[str] | None:
        """The screen mirror streams to the paired panel only (none while it is lost); unpaired: LAN discovery."""
        if not self.lumitron.pc.enabled:
            return None
        return self._mouse_scope()

    def _mouse_scope(self) -> set[str]:
        host = self.lumitron.host
        return {host} if host else set()

    async def _on_screen_select_start(self) -> None:
        if self.cfg.screen.dismiss_hud_on_select:
            self.popup_held = False
            await self._hide_corner_popup()

    def is_user_away(self) -> bool:
        """True when the screen is locked or the user has been idle >= away_idle_minutes."""
        if self.screen_locked or getattr(self, "away_idle", False):
            return True
        limit_s = max(0, self.cfg.power.away_idle_minutes) * 60
        since = getattr(self, "_idle_since", None)
        if since is None:
            since = self.away_since
        if self.idle_active and since is not None and limit_s > 0:
            elapsed = (time.monotonic() - since) + max(0, self.cfg.power.idle_screen_off_s)
            if elapsed >= limit_s:
                return True
        return False

    def _lumitron_inputs(self) -> Inputs:
        return Inputs(
            presence=self.get_presence_info()["presence"],
            screen_state=self.screen_mirror.state,
            screen_paused=self.screen_mirror.paused,
            away=self.is_user_away(),
        )

    async def _on_prepare_for_sleep(self, sleeping: bool) -> None:
        if sleeping:
            # Lumitron first, concurrently with the TV: it must be on the USB power
            # budget before the +5V rail drops, and before NetworkManager takes WiFi down.
            # begin_sleep() silences its control loop before anything else can run.
            self.lumitron.begin_sleep()
            lumitron_task = asyncio.create_task(self.lumitron.on_sleep("sleep"))
            # Own this delay lock: a quick PrepareForSleep(False) may take a new one meanwhile
            delay, self._sleep_delay = self._sleep_delay, None
            self.suspending = True
            self._cancel_manual_off_wake_watch()
            self._sync_mouse_pause()
            if self._lock_timer_task and not self._lock_timer_task.done():
                self._lock_timer_task.cancel()
                self._lock_timer_task = None
            logger.info("System suspending (PrepareForSleep=True)")
            if self.cfg.power.power_off_on_suspend:
                await self._power_off_tv("suspend")
            try:
                await lumitron_task  # bounded by pc.sleep_ack_timeout_s
            except Exception as e:
                logger.warning("Lumitron sleep event failed: %s", e)
            if self._tv:
                await self._tv.close()
            self._release(delay)
        else:
            self.suspending = False
            self._sync_mouse_pause()
            logger.info("System resumed (PrepareForSleep=False)")
            self.lumitron.on_resume()
            await self._acquire_sleep_delay_lock()
            if self.cfg.power.wake_on_boot:
                await self._wake_tv("resume", max_wait_s=25.0)
            if self._oled_black_active or self.display_mgr.blacked_out:
                self._oled_black_active = False
                await self.display_mgr.restore()

    async def _on_prepare_for_shutdown(self, shutting_down: bool) -> None:
        if shutting_down:
            self.lumitron.begin_sleep()
            delay, self._shutdown_delay = self._shutdown_delay, None
            logger.info("System shutting down (PrepareForShutdown=True)")
            try:
                await self.lumitron.on_sleep("shutdown")
            except Exception as e:
                logger.warning("Lumitron shutdown event failed: %s", e)
            self._release(delay)
        else:
            logger.info("Shutdown cancelled (PrepareForShutdown=False)")
            self.lumitron.on_resume()
            await self._acquire_shutdown_delay_lock()

    # --- Presence & Notifications ---

    def _update_away_timestamp(self) -> None:
        is_away = self.screen_locked or self.corner_parked or self.idle_active
        if is_away and self.away_since is None:
            self.away_since = time.monotonic()
        elif not is_away:
            self.away_since = None

    def get_presence_info(self) -> dict[str, Any]:
        if self.screen_locked:
            state = "locked"
        elif self.corner_parked:
            state = "away_parked"
        elif self.idle_active:
            state = "away_idle"
        else:
            state = "present"
        now = time.monotonic()
        return {
            "presence": state,
            "present": state == "present",
            "away_seconds": int(now - self.away_since) if self.away_since is not None else 0,
            "parked_seconds": int(now - self.parked_since) if self.parked_since is not None else 0,
        }

    def _updates_summary(self) -> dict[str, str | None]:
        """Newest available version per source, or None: drives the HUD icon's red update dot."""
        out: dict[str, str | None] = {"panel": None, "host": None}
        try:
            pv = panel_update_view(getattr(self.lumitron, "panel", None))
            if pv.get("state") == "available" and isinstance(pv.get("available"), str):
                out["panel"] = pv["available"]
        except Exception:
            pass
        hs = getattr(self, "host_updates", None)
        if hs is not None:
            out["host"] = hs.status().get("available")
        return out

    async def _send_desktop_notification(self, title: str, body: str) -> bool:
        """True if this OS has a desktop notification channel (it never raises)."""
        try:
            return await self.notifier.notify(title, body)
        except Exception as e:
            logger.debug("Desktop notification failed: %s", e)
            return False

    async def _send_smart_alert(self, message: str, wake: bool = False) -> dict[str, Any]:
        pinfo = self.get_presence_info()
        channels: list[str] = []
        if await self._send_desktop_notification("LG C6 Alert", message):
            channels.append("desktop")
        if not pinfo["present"]:
            if wake and self.panel_off_by_daemon:
                await self._turn_panel_on("alert")
            if self.display.has(Capability.NOTIFY):
                try:
                    await self.display.notify(message)
                    channels.append("tv_toast")
                except Exception as e:
                    logger.warning("Alert TV toast failed: %s", e)
        return {"ok": True, "presence": pinfo["presence"], "channels": channels}

    # --- KDE ScreenSaver Lock & Wayland Idle Blanking ---

    async def _on_screensaver_active_changed(self, active: bool) -> None:
        if active == self.screen_locked:
            return
        self.screen_locked = active
        self._sync_mouse_pause()
        self._update_away_timestamp()
        if getattr(self, "lumitron", None) is not None:
            self.lumitron.kick()

        if self._lock_timer_task and not self._lock_timer_task.done():
            self._lock_timer_task.cancel()
            self._lock_timer_task = None

        if active:
            logger.info("KDE screen locked")
            if not self.cfg.power.screen_off_on_lock or self.corner_parked or self.suspending:
                return
            delay = max(0.0, self.cfg.power.lock_screen_off_delay_s)

            async def _delayed_off() -> None:
                if delay > 0:
                    await asyncio.sleep(delay)
                if self.screen_locked and not self.corner_parked and not self.suspending:
                    await self._turn_panel_off("lock")

            self._lock_timer_task = asyncio.create_task(_delayed_off())
        else:
            logger.info("KDE screen unlocked")
            await self._turn_panel_on("unlock")

    async def _on_wayland_idle(self) -> None:
        self.idle_active = True
        if getattr(self, "_idle_since", None) is None:
            self._idle_since = time.monotonic()
        self._update_away_timestamp()
        if getattr(self, "lumitron", None) is not None:
            self.lumitron.kick()
        if not self.screen_locked and not self.corner_parked and not self.suspending and not self.panel_off_by_daemon:
            await self._turn_panel_off("idle")

    async def _on_display_state(self, state: str) -> None:
        """Windows display on/off (GUID_CONSOLE_DISPLAY_STATE): off (monitor timeout, or Modern Standby entry before
        its PBT_APMSUSPEND) blanks the panel with reason "display"; on undoes only that. Kept apart from the idle
        monitor's ``idle_active`` so the two never undo each other. "dimmed" changes nothing."""
        if state == "off":
            self.display_off = True
            if not self.screen_locked and not self.corner_parked and not self.suspending and not self.panel_off_by_daemon:
                await self._turn_panel_off("display")
        elif state == "on":
            self.display_off = False
            if self.panel_off_by_daemon and self.panel_off_reason == "display":
                await self._turn_panel_on("activity")

    async def _on_wayland_resume(self) -> None:
        self.idle_active = False
        self._idle_since = None
        self._update_away_timestamp()
        if self.panel_off_by_daemon and self.panel_off_reason == "idle":
            await self._turn_panel_on("activity")

    async def _on_away_idle(self) -> None:
        self.away_idle = True
        if getattr(self, "lumitron", None) is not None:
            self.lumitron.kick()

    async def _on_away_resume(self) -> None:
        self.away_idle = False
        if getattr(self, "lumitron", None) is not None:
            self.lumitron.kick()

    def _http_port(self) -> int:
        cfg = getattr(self, "cfg", None)
        corner = getattr(cfg, "corner", None)
        return int(getattr(corner, "http_port", CornerConfig.http_port))

    # --- Corner Park (keep-awake + dim + minimalist dark HUD) ---

    async def _show_corner_popup(self) -> None:
        if not self.cfg.corner.show_popup:
            return
        if self._popup_hide_task and not self._popup_hide_task.done():
            self._popup_hide_task.cancel()
            self._popup_hide_task = None
        if self._popup_proc is not None and self._popup_proc.returncode is None:
            return
        port = self._http_port()
        host = self.popup_host
        if host is not None:
            if not self._popup_inproc:
                try:
                    self._popup_inproc = bool(host.show(self.cfg.corner.position, port))
                except Exception as e:  # noqa: BLE001
                    logger.warning("In-process corner HUD failed: %s", e)
            if self._popup_inproc:
                return
        try:
            if not ui.window_path("corner").exists():
                return
            self._popup_proc = await asyncio.create_subprocess_exec(
                *ui.qml_argv("corner", [f"--corner={self.cfg.corner.position}", "--port", str(port)]),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                **ui.spawn_kwargs(),
            )
            self._popup_stderr_task = asyncio.create_task(_drain_stderr(self._popup_proc, "corner HUD"))
            logger.debug("Launched corner HUD popup (pid=%s)", self._popup_proc.pid)
        except Exception as e:
            logger.warning("Failed to launch corner HUD popup: %s", e)

    async def _hide_corner_popup(self) -> None:
        if self._popup_hide_task and not self._popup_hide_task.done():
            self._popup_hide_task.cancel()
            self._popup_hide_task = None
        if self._popup_inproc:
            self._popup_inproc = False
            try:
                self.popup_host.hide()
            except Exception as e:  # noqa: BLE001
                logger.warning("In-process corner HUD hide failed: %s", e)
        proc = self._popup_proc
        self._popup_proc = None
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _schedule_popup_hide(self, delay_s: float = 1.2) -> None:
        if self._popup_hide_task and not self._popup_hide_task.done():
            self._popup_hide_task.cancel()

        async def _delayed_hide() -> None:
            await asyncio.sleep(delay_s)
            if not self.corner_parked and not self.popup_held:
                await self._hide_corner_popup()

        self._popup_hide_task = asyncio.create_task(_delayed_hide())

    async def _restart_idle_monitor(self) -> None:
        if self._idle_monitor:
            self._idle_monitor.stop()
            self._idle_monitor = None
        if self._idle_task:
            self._idle_task.cancel()
            self._idle_task = None
        self._start_idle_monitor()

    def _start_idle_monitor(self) -> None:
        if self.cfg.power.idle_screen_off_s > 0:
            self._idle_monitor = self.os.idle_monitor(
                timeout_ms=self.cfg.power.idle_screen_off_s * 1000,
                on_idle=self._on_wayland_idle,
                on_resume=self._on_wayland_resume,
                poll_interval_s=self.cfg.power.idle_poll_interval_s,
            )
            self._idle_task = asyncio.create_task(self._idle_monitor.run())

    def _start_away_idle_monitor(self) -> None:
        mins = self.cfg.power.away_idle_minutes
        if mins > 0:
            self._away_idle_monitor = self.os.idle_monitor(
                timeout_ms=mins * 60 * 1000,
                on_idle=self._on_away_idle,
                on_resume=self._on_away_resume,
                poll_interval_s=self.cfg.power.idle_poll_interval_s,
            )
            self._away_idle_task = asyncio.create_task(self._away_idle_monitor.run())

    async def _apply_live_config(self, query: dict[str, list[str]]) -> dict[str, Any]:
        changed = False
        if "dim_percent" in query:
            try:
                val = max(0, min(100, int(query["dim_percent"][0])))
                self.cfg.corner.dim_percent = val
                await self.display_mgr.set_dim_percent(val)
                changed = True
            except ValueError:
                pass
        if "normal_brightness" in query:
            try:
                val = max(0, min(100, int(query["normal_brightness"][0])))
                # Being set from the HUD (pointer off the corner): show the real level, not
                # the dimmed one. KDE persists brightness itself, so nothing goes in our config.
                restore_at = getattr(self.display_mgr, "restore_at", None)
                if self.display_mgr.is_dimmed and not self.corner_parked and not self._oled_black_active:
                    if restore_at is not None:
                        await restore_at(val)  # one write: no flash of the old level (DDC/CI)
                    else:
                        await self.display_mgr.restore()
                        await self.display_mgr.set_brightness(val)
                else:
                    await self.display_mgr.set_brightness(val)
            except ValueError:
                pass
            except Exception as e:
                logger.warning("Setting KDE brightness failed: %s", e)
        if "idle_screen_off_s" in query:
            try:
                secs = max(0, int(query["idle_screen_off_s"][0]))
                if secs != self.cfg.power.idle_screen_off_s:
                    self.cfg.power.idle_screen_off_s = secs
                    await self._restart_idle_monitor()
                    changed = True
            except ValueError:
                pass
        if "keep_awake" in query:
            want = query["keep_awake"][0].lower() in ("1", "true", "yes", "on")
            c = self.cfg.corner
            if want != (c.inhibit_sleep or c.inhibit_screensaver):
                c.inhibit_sleep = c.inhibit_screensaver = c.inhibit_systemd = want
                changed = True
                logger.info("Keep awake while parked: %s", "on" if want else "off")
                if self.corner_parked and self.inhibitor:  # parked now: apply at once, not at the next park
                    await self.inhibitor.uninhibit()
                    if want:
                        await self.inhibitor.inhibit()
        if "corner" in query:
            choice = corner_choice(query["corner"][0])
            if choice is not None and await self.set_corner_choice(choice, save=False):
                changed = True
        if "screen_dismiss_hud" in query:
            raw_d = query["screen_dismiss_hud"][0].lower()
            want = raw_d in ("1", "true", "yes", "on")
            if want != self.cfg.screen.dismiss_hud_on_select:
                self.cfg.screen.dismiss_hud_on_select = want
                changed = True
        if changed:
            self.cfg.save()
        if self.display_mgr.normal_pct is None:
            await self.display_mgr.get_enabled_outputs()  # reads KDE's brightness
        return {
            "dim_percent": self.cfg.corner.dim_percent,
            "normal_brightness": self.display_mgr.normal_pct,
            "idle_screen_off_s": self.cfg.power.idle_screen_off_s,
            "show_popup": self.cfg.corner.show_popup,
            "corner": self.cfg.corner.choice,
            "screen_dismiss_hud": self.cfg.screen.dismiss_hud_on_select,
            "keep_awake": self.cfg.corner.inhibit_sleep or self.cfg.corner.inhibit_screensaver,
        }

    async def set_corner_choice(self, choice: str, save: bool = True) -> bool:
        """Settings tab / tray: move the hot corner, or turn it off ("none"), at once. True if it changed.

        A park in progress ends first (dim lifted, keep-awake released) and an open HUD closes, since it sits at
        the old corner. The hot corner is then re-installed (Linux: the KWin script reloads; Windows: the
        polling thread reads the new position) or removed. The next park opens the HUD at the new corner."""
        lock = getattr(self, "_corner_lock", None)
        if lock is None:
            lock = self._corner_lock = asyncio.Lock()
        async with lock:   # install/uninstall run on threads: two quick picks must not finish out of order
            return await self._set_corner_choice(choice, save)

    async def _set_corner_choice(self, choice: str, save: bool) -> bool:
        c = self.cfg.corner
        if not c.set_choice(choice):
            return False
        logger.info("Hot corner: %s", c.choice)
        if self.corner_parked:
            await self._on_corner_unpark()
        self.popup_held = False
        await self._hide_corner_popup()
        hot = self.os.hot_corner()
        try:
            if c.enabled:
                await asyncio.to_thread(hot.install, c, True)
            else:
                await asyncio.to_thread(hot.uninstall)
        except Exception as e:  # noqa: BLE001 - the setting is saved either way
            logger.warning("Applying the hot corner failed: %s", e)
        if save:
            self.cfg.save()
        return True

    async def _get_audio_state(self) -> dict[str, Any]:
        sinks, default_sink = await self.audio_mgr.list_sinks()
        return {
            **merge_sinks_with_config(sinks, default_sink, self.cfg.audio),
            "available": bool(getattr(self.audio_mgr, "available", True)),
        }

    async def _update_audio_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        changed = False
        sink = str(payload.get("sink") or "").strip()

        if sink:
            if "selected" in payload:
                want_selected = bool(payload["selected"])
                if want_selected and sink not in self.cfg.audio.quick_sinks:
                    self.cfg.audio.quick_sinks.append(sink)
                    changed = True
                elif not want_selected and sink in self.cfg.audio.quick_sinks:
                    self.cfg.audio.quick_sinks = [s for s in self.cfg.audio.quick_sinks if s != sink]
                    changed = True

            if "label" in payload:
                label = str(payload["label"] or "").strip()
                prev = self.cfg.audio.sink_labels.get(sink, "")
                if label:
                    if prev != label:
                        self.cfg.audio.sink_labels[sink] = label
                        changed = True
                else:
                    if sink in self.cfg.audio.sink_labels:
                        del self.cfg.audio.sink_labels[sink]
                        changed = True

        if "quick_sinks" in payload and isinstance(payload["quick_sinks"], list):
            new_quick: list[str] = []
            for item in payload["quick_sinks"]:
                if isinstance(item, str) and item.strip() and item.strip() not in new_quick:
                    new_quick.append(item.strip())
            if new_quick != self.cfg.audio.quick_sinks:
                self.cfg.audio.quick_sinks = new_quick
                changed = True

        if "sink_labels" in payload and isinstance(payload["sink_labels"], dict):
            new_labels = {
                str(k).strip(): str(v).strip()
                for k, v in payload["sink_labels"].items()
                if isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
            }
            if new_labels != self.cfg.audio.sink_labels:
                self.cfg.audio.sink_labels = new_labels
                changed = True

        if changed:
            self.cfg.save()
        return await self._get_audio_state()

    async def _on_corner_park(self) -> None:
        self._unpark_pending = False
        if self._popup_hide_task and not self._popup_hide_task.done():
            self._popup_hide_task.cancel()
            self._popup_hide_task = None
        if self.corner_parked:
            return
        self.corner_parked = True
        self.parked_since = time.monotonic()
        self._update_away_timestamp()
        logger.info(">>> CORNER PARK: Inhibiting sleep (dim=%d%%)", self.cfg.corner.dim_percent)
        if self.inhibitor:
            await self.inhibitor.inhibit()
        if self.display_mgr.normal_pct is None:
            await self.display_mgr.get_enabled_outputs()  # first park since start: learn normal
        if not self.corner_parked:
            return  # unparked meanwhile (left the corner, or the corner was turned off / moved)
        # HUD first: its dim readout counts down while the dim lands, instead of after it.
        await self._show_corner_popup()
        if not self.corner_parked:
            # Left the corner while the HUD came up: that unpark's restore ran on an undimmed screen, so dimming
            # now would stick with nothing left to lift it.
            return
        await self.display_mgr.dim()

    async def _on_corner_standby(self) -> None:
        if not self.corner_parked or not self.display.has(Capability.STANDBY):
            return
        self.standby_by_corner = True
        self._standby_at = time.monotonic()
        self._cancel_manual_off_wake_watch()
        logger.info(">>> CORNER LEFT-CLICK: Putting LG C6 into full standby (keeps the PC awake)")
        await self._hide_corner_popup()
        await self._power_off_tv("corner_click")
        self._arm_standby_wake_watch()
        # Restore KWin dimming after the TV goes dark so HDMI wake doesn't collide with kscreen-doctor
        await asyncio.sleep(0.4)
        await self.display_mgr.restore()

    # --- Corner-click standby: wake again on pointer activity (after a short grace) ---

    def _in_standby_grace(self) -> bool:
        if not self.standby_by_corner or self._standby_at is None:
            return False
        return time.monotonic() - self._standby_at < max(0.0, self.cfg.corner.standby_wake_grace_s)

    def _arm_standby_wake_watch(self) -> None:
        self._cancel_standby_wake_watch()
        self._cancel_manual_off_wake_watch()
        self._standby_watch_task = asyncio.create_task(self._standby_wake_watch())

    def _cancel_standby_wake_watch(self) -> None:
        task = self._standby_watch_task
        self._standby_watch_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    def _tv_is_off(self) -> bool:
        return (not self.tv_connected) or (not getattr(self, "tv_power_on", True))

    def _handle_tv_power_state(self, payload: dict[str, Any]) -> None:
        if tv_power_going_down(payload):
            if getattr(self, "tv_power_on", True):
                logger.info(
                    "LG C6 entering standby (%s)",
                    payload.get("processing") or payload.get("state") or "standby",
                )
            self.tv_power_on = False
            self._arm_manual_off_wake_watch()
        elif payload.get("state"):
            if not getattr(self, "tv_power_on", False):
                logger.info("LG C6 power state active (%s)", payload.get("state"))
            self.tv_power_on = True
            self._cancel_manual_off_wake_watch()

    def _arm_manual_off_wake_watch(self) -> None:
        if not self.cfg.power.wake_on_pointer_when_off:
            return
        if not self._tv_is_off() or self.suspending or self.standby_by_corner or self._stop_event.is_set():
            return
        task = getattr(self, "_manual_off_watch_task", None)
        if task is not None and not task.done():
            return
        self._manual_off_watch_task = asyncio.create_task(self._manual_off_wake_watch())

    def _cancel_manual_off_wake_watch(self) -> None:
        task = getattr(self, "_manual_off_watch_task", None)
        self._manual_off_watch_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    async def _manual_off_wake_watch(self) -> None:
        """When the TV is off (e.g. turned off manually), wake it on pointer activity after a grace window."""
        try:
            grace = max(0.0, self.cfg.power.pointer_wake_grace_s)
            if grace > 0:
                await asyncio.sleep(grace)
            while (
                self.cfg.power.wake_on_pointer_when_off
                and self._tv_is_off()
                and not self.suspending
                and not self.standby_by_corner
                and not self._stop_event.is_set()
            ):
                try:
                    seen = await wait_for_pointer_activity()
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.warning("Pointer watch while TV is off failed: %s", e)
                    return
                if not seen:
                    return
                if not self._tv_is_off() or self.suspending or self.standby_by_corner or self._stop_event.is_set():
                    return
                logger.info("Pointer activity while TV is off: waking LG C6")
                ok = await self._wake_tv("pointer_activity", max_wait_s=25.0)
                if ok:
                    if self._oled_black_active or self.display_mgr.blacked_out:
                        self._oled_black_active = False
                        await self.display_mgr.restore()
                    return
                # TV didn't answer (e.g. unplugged); cool down before watching again
                await asyncio.sleep(15.0)
        finally:
            if getattr(self, "_manual_off_watch_task", None) is asyncio.current_task():
                self._manual_off_watch_task = None

    def _wake_from_corner_standby(self, reason: str) -> None:
        if not self.standby_by_corner:
            return
        self.standby_by_corner = False
        self._standby_at = None
        self._cancel_standby_wake_watch()
        self._cancel_manual_off_wake_watch()
        # Long enough to ride out a TV still finishing its shutdown before the WoL lands.
        asyncio.create_task(self._wake_tv(reason, max_wait_s=30.0))

    async def _standby_wake_watch(self) -> None:
        """After the grace window, any pointer movement or click wakes the TV (event-driven)."""
        if self._standby_at is not None:
            remaining = self.cfg.corner.standby_wake_grace_s - (time.monotonic() - self._standby_at)
            if remaining > 0:
                await asyncio.sleep(remaining)
        if not self.standby_by_corner:
            return
        try:
            seen = await wait_for_pointer_activity()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("Pointer watch after corner standby failed: %s", e)
            seen = False
        if not self.standby_by_corner:
            return
        if seen:
            logger.info("Pointer activity while TV is in corner standby: waking it")
            self._wake_from_corner_standby("pointer_activity")
        elif not self.corner_parked:
            # No readable pointer device: fall back to leaving the corner as the signal.
            self._wake_from_corner_standby("corner_unpark")

    async def _on_corner_unpark(self) -> None:
        if not self.corner_parked:
            return
        self.corner_parked = False
        self.parked_since = None
        self._update_away_timestamp()
        logger.info("<<< CORNER UNPARK: Restoring display & releasing inhibition")
        if self.standby_by_corner:
            if self._in_standby_grace():
                logger.info("Left the corner within the standby grace: ignored; further movement wakes the TV")
            else:
                self._wake_from_corner_standby("corner_unpark")
        if self.panel_off_by_daemon and self.panel_off_reason == "corner":
            await self._turn_panel_on("corner")
        # Leaving the corner always lifts the dim, even onto the HUD card (it sits at the corner, so the pointer
        # usually leaves across it): a hold only keeps the HUD open. The dim slider previews through /config.
        await self.display_mgr.restore()
        if not self.popup_held:
            self._schedule_popup_hide(1.2)
        if self.inhibitor:
            await self.inhibitor.uninhibit()

    async def _handle_http_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=2.0)
            parts = request_line.decode("utf-8", errors="ignore").split()
            method = parts[0].upper() if len(parts) >= 1 else "GET"
            raw_target = parts[1] if len(parts) >= 2 else "/"
            parsed = urlsplit(raw_target)
            path = parsed.path
            query = parse_qs(parsed.query)

            headers: dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=1.0)
                if not line or line == b"\r\n":
                    break
                decoded = line.decode("utf-8", errors="ignore").strip()
                if ":" in decoded:
                    hk, hv = decoded.split(":", 1)
                    headers[hk.strip().lower()] = hv.strip()

            req_body = b""
            too_big = False
            bad_body = ""
            if "content-length" in headers:
                try:
                    clen = int(headers["content-length"])
                    if clen < 0:
                        raise ValueError
                except ValueError:
                    clen = 0
                    bad_body = "bad Content-Length"
                if clen > MAX_HTTP_BODY:
                    too_big = True  # answered 413 without reading it
                elif clen > 0:
                    try:
                        req_body = await asyncio.wait_for(reader.readexactly(clen), timeout=2.0)
                    except Exception:
                        req_body = b""
                        bad_body = "truncated request body"  # never act on a partial body

            def _parse_json_body() -> dict[str, Any]:
                if not req_body:
                    return {}
                try:
                    data = json.loads(req_body.decode("utf-8"))
                    return data if isinstance(data, dict) else {}
                except Exception:
                    return {}

            csrf_why = _csrf_problem(method, path, query, headers)
            status = "200 OK"
            if csrf_why:
                status = HTTP_STATUS[403]
                body = (json.dumps({"error": csrf_why}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif too_big:
                status = HTTP_STATUS[413]
                body = (json.dumps({"error": f"request body over {MAX_HTTP_BODY} bytes"}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif bad_body:
                status = HTTP_STATUS[400]
                body = (json.dumps({"error": bad_body}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path.startswith("/lumitron/setup/"):  # "Set up panel" over USB (panel_setup.py)
                code, payload = await self._setup_service().http(method, path, req_body, headers)
                status = HTTP_STATUS.get(code, f"{code} Error")
                body = (json.dumps(payload) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path.startswith("/lumitron/"):
                code, payload = await self._lumitron_http(method, path, req_body, query)
                status = HTTP_STATUS.get(code, f"{code} Error")
                body = (json.dumps(payload) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/quit":
                # Same as the tray's Quit (clean shutdown). POST + a custom header: a web page cannot send that
                # cross-site without a CORS preflight, which this server never grants.
                if method != "POST" or headers.get("x-lumitron") != "quit":
                    status = HTTP_STATUS[403]
                    body = (json.dumps({"error": "POST with header X-Lumitron: quit"}) + "\n").encode("utf-8")
                else:
                    logger.info("Quit requested over the local HTTP port")
                    asyncio.get_running_loop().call_later(0.1, self._stop_event.set)
                    body = (json.dumps({"ok": True}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path in ("/restart", "/panel-restart", "/panel-hard-restart"):
                # Tray "Restart Lumitron" / "Restart panel" / "Hard restart panel" (Linux tray). Same guard as /quit.
                want = path.lstrip("/")
                ctype = "application/json"
                if method != "POST" or headers.get("x-lumitron") != want:
                    status = HTTP_STATUS[403]
                    body = (json.dumps({"error": f"POST with header X-Lumitron: {want}"}) + "\n").encode("utf-8")
                elif path == "/restart":
                    why = self.restart_service()
                    if why:
                        status = HTTP_STATUS[409]
                    body = (json.dumps({"ok": why is None, **({"error": why} if why else {})}) + "\n").encode("utf-8")
                elif path == "/panel-hard-restart":
                    asyncio.create_task(self.hard_restart_panel_usb())
                    status = HTTP_STATUS[202]
                    body = (json.dumps({"ok": True}) + "\n").encode("utf-8")
                else:
                    asyncio.create_task(self.restart_panel_usb())
                    status = HTTP_STATUS[202]
                    body = (json.dumps({"ok": True}) + "\n").encode("utf-8")
            elif path == "/park":
                if self.cfg.corner.enabled:  # corner "None": a KWin script still unloading may send one more
                    asyncio.create_task(self._on_corner_park())
                body = b"OK\n"
                ctype = "text/plain"
            elif path == "/unpark":
                asyncio.create_task(self._on_corner_unpark())
                body = b"OK\n"
                ctype = "text/plain"
            elif path == "/corner-standby":
                asyncio.create_task(self._on_corner_standby())
                body = b"OK\n"
                ctype = "text/plain"
            elif path == "/popup-hold":
                hold_val = query.get("hold", ["0"])[0] in ("1", "true", "yes")
                try:
                    seq = float(query["seq"][0]) if "seq" in query else None
                except ValueError:
                    seq = None
                # Hold and release race on separate connections: a hold overtaken by its release must not pin
                # the dim on after the pointer has gone, so one older than the newest seen changes nothing.
                stale = seq is not None and seq <= self._popup_hold_seq
                logger.debug("HUD hold=%d seq=%s%s (parked=%s, dimmed=%s)", hold_val, seq, " STALE" if stale else "",
                             self.corner_parked, self.display_mgr.is_dimmed)
                if seq is not None and not stale:
                    self._popup_hold_seq = seq
                if not stale:
                    self.popup_held = hold_val
                    if hold_val:
                        if self._popup_hide_task and not self._popup_hide_task.done():
                            self._popup_hide_task.cancel()
                            self._popup_hide_task = None
                    elif not self.corner_parked:
                        asyncio.create_task(self.display_mgr.restore())
                        self._schedule_popup_hide(0.25)
                body = b"OK\n"
                ctype = "text/plain"
            elif path == "/config":
                if "dim_percent" in query and self.popup_held and not self.display_mgr.is_dimmed:
                    self.display_mgr.is_dimmed = True
                cfg_payload = await self._apply_live_config(query)
                body = (json.dumps(cfg_payload) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/dim-state":
                # Cheap, fast-polled by the corner HUD to animate its dim readout.
                body = (json.dumps({
                    "dimmed": self.display_mgr.is_dimmed,
                    "dim_percent": self.display_mgr.dim_percent,
                    "normal_brightness": self.display_mgr.normal_pct,
                }) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/preview-dim":
                active = query.get("active", ["0"])[0] in ("1", "true", "yes")
                if not active and not self.corner_parked:
                    asyncio.create_task(self.display_mgr.restore())
                body = b"OK\n"
                ctype = "text/plain"
            elif (path in ("/tv/volume", "/tv/mute") and not self.display.has(Capability.VOLUME)) or (
                path == "/tv/standby" and not self.display.has(Capability.STANDBY)
            ):
                status = "409 Conflict"
                body = (json.dumps({"error": "unsupported", "backend": self.display.name}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/tv/volume":
                try:
                    lvl = max(0, min(100, int(query.get("level", ["0"])[0])))
                    await self.display.set_volume(lvl, timeout_s=2.0)
                    self.tv_volume = lvl
                    body = (json.dumps({"volume": lvl}) + "\n").encode("utf-8")
                except Exception as e:
                    status = "500 Internal Server Error"
                    body = (json.dumps({"error": str(e)}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/tv/mute":
                try:
                    muted = query.get("muted", ["1"])[0] in ("1", "true", "yes")
                    await self.display.set_mute(muted, timeout_s=2.0)
                    self.tv_muted = muted
                    body = (json.dumps({"muted": muted}) + "\n").encode("utf-8")
                except Exception as e:
                    status = "500 Internal Server Error"
                    body = (json.dumps({"error": str(e)}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/tv/standby":
                asyncio.create_task(self._power_off_tv("hud_button"))
                body = b'{"ok": true}\n'
                ctype = "application/json"
            elif path == "/audio/sinks":
                audio_state = await self._get_audio_state()
                body = (json.dumps(audio_state) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/audio/select":
                try:
                    data = _parse_json_body() if method == "POST" else {}
                    sink_name = str(data.get("sink") or query.get("sink", [""])[0]).strip()
                    await self.audio_mgr.set_default_sink(sink_name)
                    audio_state = await self._get_audio_state()
                    body = (json.dumps(audio_state) + "\n").encode("utf-8")
                except Exception as e:
                    status = _error_status(e, "400 Bad Request" if isinstance(e, ValueError) else "500 Internal Server Error")
                    body = (json.dumps({"error": str(e)}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/audio/mute":
                try:
                    data = _parse_json_body() if method == "POST" else {}
                    muted_val: bool | None = None
                    if "muted" in data and data["muted"] is not None:
                        muted_val = bool(data["muted"])
                    elif "muted" in query:
                        raw_m = query["muted"][0].lower()
                        if raw_m in ("1", "true", "yes"):
                            muted_val = True
                        elif raw_m in ("0", "false", "no"):
                            muted_val = False
                    if muted_val is None:
                        cur = await self._get_audio_state()
                        muted_val = not bool(cur.get("default_muted", False))
                    await self.audio_mgr.set_all_sinks_mute(muted_val)
                    audio_state = await self._get_audio_state()
                    body = (json.dumps(audio_state) + "\n").encode("utf-8")
                except Exception as e:
                    status = _error_status(e)
                    body = (json.dumps({"error": str(e)}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/audio/config":
                try:
                    if method == "POST":
                        data = _parse_json_body()
                    else:
                        data = {}
                        if "sink" in query:
                            data["sink"] = query["sink"][0]
                        if "selected" in query:
                            data["selected"] = query["selected"][0] in ("1", "true", "yes")
                        if "label" in query:
                            data["label"] = query["label"][0]
                    audio_state = await self._update_audio_config(data)
                    body = (json.dumps(audio_state) + "\n").encode("utf-8")
                except Exception as e:
                    status = "500 Internal Server Error"
                    body = (json.dumps({"error": str(e)}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/bluetooth":
                try:
                    data = _parse_json_body() if method == "POST" else {}
                    enabled_val: bool | None = None
                    if "enabled" in data and data["enabled"] is not None:
                        enabled_val = bool(data["enabled"])
                    elif "enabled" in query:
                        raw_e = query["enabled"][0].lower()
                        if raw_e in ("1", "true", "yes", "on"):
                            enabled_val = True
                        elif raw_e in ("0", "false", "no", "off"):
                            enabled_val = False
                    if method == "POST" or enabled_val is not None:
                        if enabled_val is None:
                            cur = await self.bt_mgr.get_state()
                            enabled_val = not bool(cur.get("enabled", False))
                        bt_state = await self.bt_mgr.set_enabled(enabled_val)
                    else:
                        bt_state = await self.bt_mgr.get_state()
                    body = (json.dumps(bt_state) + "\n").encode("utf-8")
                except Exception as e:
                    status = _error_status(e)
                    body = (json.dumps({"error": str(e)}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/mouse":
                try:
                    data = _parse_json_body() if method == "POST" else {}
                    enabled_val = None
                    if "enabled" in data and data["enabled"] is not None:
                        enabled_val = bool(data["enabled"])
                    elif "enabled" in query:
                        raw_m = query["enabled"][0].lower()
                        if raw_m in ("1", "true", "yes", "on"):
                            enabled_val = True
                        elif raw_m in ("0", "false", "no", "off"):
                            enabled_val = False
                    if method == "POST" or enabled_val is not None:
                        if enabled_val is None:
                            enabled_val = not self.mouse_tracker.enabled
                        mouse_state = await self.mouse_tracker.set_enabled(enabled_val)
                    else:
                        mouse_state = self.mouse_tracker.get_state()
                    body = (json.dumps(mouse_state) + "\n").encode("utf-8")
                except Exception as e:
                    status = _error_status(e)
                    body = (json.dumps({"error": str(e)}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/screen":
                try:
                    data = _parse_json_body() if method == "POST" else {}
                    action = str(data.get("action") or query.get("action", [""])[0] or "")
                    sm = self.screen_mirror
                    if action in ("toggle", "select", "reselect"):
                        # May wait on KDE's screen-share dialog the first time: answer quickly
                        # with the interim ("starting") state and let it finish in the background.
                        coro = {
                            "toggle": sm.toggle,
                            "select": lambda: sm.select(from_last=False),
                            "reselect": sm.reselect,
                        }[action]()
                        task = asyncio.create_task(coro)
                        try:
                            screen_state = await asyncio.wait_for(asyncio.shield(task), timeout=0.5)
                        except asyncio.TimeoutError:
                            screen_state = sm.get_state()
                    elif action == "rect":
                        screen_state = await sm.update_rect(data)
                    elif action in ("still", "stream"):
                        if "x" in data:
                            await sm.update_rect(data)  # final box rides along with the commit
                        was_selecting = sm.state == "selecting"
                        screen_state = await sm.commit(action)
                        if action == "still" and was_selecting and sm.state == "off":
                            self.lumitron.note_screen_still()
                            if self.cfg.screen.save_on_click and self.cfg.screen.recent_keep > 0 and self.lumitron.host:
                                asyncio.create_task(self._capture_recent_after_still(self.lumitron.host))
                    elif action == "config":
                        save_on_click = data.get("save_on_click") if "save_on_click" in data else None
                        recent_keep = data.get("recent_keep") if "recent_keep" in data else None
                        if save_on_click is not None and not isinstance(save_on_click, bool):
                            status = HTTP_STATUS[400]
                            body = (json.dumps({"error": "save_on_click must be a boolean"}) + "\n").encode("utf-8")
                            ctype = "application/json"
                            screen_state = None
                        else:
                            if recent_keep is not None:
                                if isinstance(recent_keep, bool) or not isinstance(recent_keep, int):
                                    status = HTTP_STATUS[400]
                                    body = (json.dumps({"error": "recent_keep must be an integer 0..5"}) + "\n").encode("utf-8")
                                    ctype = "application/json"
                                    screen_state = None
                                else:
                                    sm.set_recent_config(save_on_click=save_on_click, recent_keep=recent_keep)
                                    self.recent_store.set_keep(self.cfg.screen.recent_keep)
                                    screen_state = sm.get_state()
                            else:
                                sm.set_recent_config(save_on_click=save_on_click)
                                screen_state = sm.get_state()
                    elif action == "cancel":
                        screen_state = await sm.cancel()
                    elif action == "stop":
                        screen_state = await sm.stop()
                    elif action == "dump":
                        screen_state = await sm.dump()
                    elif action == "contrast":
                        screen_state = await sm.set_contrast(data if data else {
                            k: query[k][0] for k in ("value", "delta") if k in query
                        })
                    else:
                        screen_state = sm.get_state()
                    if sm.take_save_flag():
                        self.cfg.save()
                    if screen_state is not None:
                        screen_state = {**screen_state, "can_grab": self.can_grab_screen()}
                        body = (json.dumps(screen_state) + "\n").encode("utf-8")
                except Exception as e:
                    logger.exception("/screen handler failed")
                    status = "500 Internal Server Error"
                    body = (json.dumps({"error": str(e)}) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/lumitron":
                data = _parse_json_body() if method == "POST" else {}
                action = str(data.get("action") or query.get("action", [""])[0] or "")
                if action == "push":
                    self.lumitron.force_push()
                body = (json.dumps(self.lumitron.get_state()) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/alert":
                msg_text = query.get("message", ["Agent notification"])[0]
                wake_flag = query.get("wake", ["0"])[0] in ("1", "true", "yes")
                res = await self._send_smart_alert(msg_text, wake=wake_flag)
                body = (json.dumps(res) + "\n").encode("utf-8")
                ctype = "application/json"
            elif path == "/status":
                pinfo = self.get_presence_info()
                disp, audio_state, bt_state = await asyncio.gather(
                    self.display_mgr.get_display_info(),
                    self._get_audio_state(),
                    self.bt_mgr.get_state(),
                )
                payload: dict[str, Any] = {
                    **pinfo,
                    "corner_parked": self.corner_parked,
                    "popup_held": self.popup_held,
                    "screen_locked": self.screen_locked,
                    "panel_off_by_daemon": self.panel_off_by_daemon,
                    "panel_off_reason": self.panel_off_reason,
                    "dimmed": self.display_mgr.is_dimmed,
                    "dim_percent": self.cfg.corner.dim_percent,
                    "normal_brightness": self.display_mgr.normal_pct,
                    "tv_connected": self.tv_connected,
                    "tv_volume": self.tv_volume,
                    "tv_muted": self.tv_muted,
                    "current_app_id": self.current_app_id,
                    "tv_ip": self.cfg.tv.ip,
                    "pc_input": self.cfg.tv.pc_input,
                    "display_backend": self.display.name,
                    "display_caps": sorted(self.display.capabilities),
                    "display": disp,
                    "audio": audio_state,
                    "bluetooth": bt_state,
                    "mouse": self.mouse_tracker.get_state(),
                    "telemetry": (self.telemetry_sender.get_state()
                                  if getattr(self, "telemetry_sender", None) is not None else None),
                    "audio_link": (self.audio_link_sender.get_state()
                                   if getattr(self, "audio_link_sender", None) is not None else None),
                    "marquee": (self.marquee_link_sender.get_state()
                                if getattr(self, "marquee_link_sender", None) is not None else None),
                    "screen": {**self.screen_mirror.get_state(), "can_grab": self.can_grab_screen()},
                    "lumitron": self.lumitron.get_state(),
                    "updates": self._updates_summary(),
                    "platform": self.os.name,
                    "capabilities": {
                        **self.os.caps._asdict(),
                        # DDC/CI brightness dims the desktop even where the OS layer has no dimmer (Windows)
                        "desktop_dim": self.os.caps.desktop_dim or bool(getattr(self.display_mgr, "supported", False)),
                    },
                }
                body = (json.dumps(payload) + "\n").encode("utf-8")
                ctype = "application/json"
            else:
                status = "404 Not Found"
                body = b"Not Found\n"
                ctype = "text/plain"

            resp = (
                f"HTTP/1.1 {status}\r\n"
                f"Content-Type: {ctype}\r\n"
                f"Content-Length: {len(body)}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("utf-8") + body
            writer.write(resp)
            await writer.drain()
        except Exception as e:
            logger.debug("HTTP handler error: %s", e)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    def _setup_service(self) -> Any:
        svc = getattr(self, "_setup_svc", None)
        if svc is None:
            from .panel_setup import SetupService

            b = self.lumitron
            svc = self._setup_svc = SetupService(b.save_pairing, lambda: (b.pc.device_id, b.pc.token))
        return svc

    async def restart_panel_usb(self) -> bool:
        """Tray "Restart panel": reset the panel over its USB cable; the result goes to the log and a toast."""
        ok, msg = await self._setup_service().restart_usb_panel()
        (logger.info if ok else logger.warning)("Restart panel: %s", msg)
        await self._send_desktop_notification("Lumitron", ("Panel " + msg) if ok else "Couldn't restart the panel: " + msg)
        return ok

    async def hard_restart_panel_usb(self) -> bool:
        """Tray "Hard restart panel": esptool RTS reset over USB (recovers a panel stuck in ROM download mode)."""
        ok, msg = await self._setup_service().hard_restart_usb_panel()
        (logger.info if ok else logger.warning)("Hard restart panel: %s", msg)
        await self._send_desktop_notification(
            "Lumitron", ("Panel " + msg) if ok else "Couldn't hard-restart the panel: " + msg
        )
        return ok

    def _set_host_updates(self, on: bool) -> None:
        """Start or stop the PC app's own update checks ([updates] check_host; the Settings toggle)."""
        if on and self.host_updates is None:
            # "Update now": Windows launches the installer, which waits for this process to exit; a Linux uv tool
            # install has already replaced the app, so systemd restarts the unit
            self.host_updates = HostUpdateSource(
                get_channel=lambda: self.cfg.updates.channel,
                on_restart=self._restart_after_host_update,
            )
            self.update_notifier.register_source(self.host_updates)
        elif not on and self.host_updates is not None:
            self.update_notifier.unregister_source("host")
            self.host_updates = None

    def _restart_after_host_update(self) -> str | None:
        """HostUpdateSource.on_restart: None once the restart is under way, else why it can't restart."""
        if sys.platform == "win32":
            self._stop_event.set()   # the installer waits for this process, then relaunches the app
            return None
        return self.restart_service()

    def restart_service(self) -> str | None:
        """Tray "Restart Lumitron" on Linux: systemd restarts the unit (daemon + the tray it starts).
        Returns an error string when this daemon wasn't started by systemd (nothing would bring it back)."""
        import shutil
        import subprocess

        if not os.environ.get("INVOCATION_ID") or not shutil.which("systemctl"):
            return "this daemon wasn't started by systemd: quit it and start it again"
        # A full restart: an open Manager window closes too and the new daemon reopens it (new QML picked up).
        try:
            open_ui = subprocess.run(["systemctl", "--user", "is-active", "--quiet", LUMITRON_UI_UNIT],
                                     timeout=3).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            open_ui = False
        if open_ui:
            self.mark_reopen_manager()   # never raises: a marker problem must not block the restart
            subprocess.run(["systemctl", "--user", "--no-block", "stop", LUMITRON_UI_UNIT], timeout=3)
        # --no-block: queue the job and return; systemd stops this process as part of it.
        subprocess.Popen(["systemctl", "--user", "--no-block", "restart", SYSTEMD_UNIT],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        logger.info("Restart Lumitron requested: systemctl --user restart %s", SYSTEMD_UNIT)
        return None

    def _reopen_marker(self) -> Path:
        return (getattr(self, "os", None) or oslayer.current()).paths.state_dir / "reopen-manager"

    def mark_reopen_manager(self) -> None:
        """Restart Lumitron with the Manager open: the next daemon start reopens it (see reopen_manager_after_restart)."""
        try:
            p = self._reopen_marker()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(str(time.time()))
        except Exception as e:  # noqa: BLE001
            logger.debug("Reopen marker: %s", e)

    async def reopen_manager_after_restart(self, delay_s: float = 2.0) -> bool:
        """At start: a fresh marker (a restart within REOPEN_WINDOW_S) reopens the Manager; a stale one is dropped."""
        try:
            p = self._reopen_marker()
            stamp = float(p.read_text().strip() or 0)
            p.unlink()
        except (OSError, ValueError):
            return False
        if time.time() - stamp > REOPEN_WINDOW_S:
            return False
        await asyncio.sleep(delay_s)   # the old Manager unit/process may still be going away
        code, _ = await self._open_lumitron_ui()
        logger.info("Reopened the Lumitron Manager after a restart (%s)", code)
        return code == 200

    # --- Lumitron HTTP API (/lumitron/*) ---
    async def _lumitron_http(
        self, method: str, path: str, raw: bytes, query: dict[str, list[str]] | None = None
    ) -> tuple[int, dict[str, Any]]:
        """Route /lumitron/*. Handlers only change
        daemon state and kick the control loop; the panel I/O happens there."""
        b = self.lumitron
        try:
            data = json.loads(raw.decode("utf-8"), parse_constant=_no_nan) if raw.strip() else {}
        except (ValueError, UnicodeDecodeError) as e:
            return 400, {"error": f"invalid JSON body: {e}"}
        if not isinstance(data, dict):
            return 400, {"error": "the body must be a JSON object"}
        routes: dict[str, tuple[str, ...]] = {
            "/lumitron/scenes": ("GET",), "/lumitron/config": ("GET", "PUT"), "/lumitron/select": ("POST",),
            "/lumitron/dim": ("POST", "DELETE"), "/lumitron/ui": ("POST",), "/lumitron/state": ("GET",),
            "/lumitron/health": ("GET",), "/lumitron/phone-qr": ("GET",),
            "/lumitron/display": ("GET", "PUT"), "/lumitron/display/pair": ("POST",),
            "/lumitron/settings": ("PUT",), "/lumitron/orientation-preview": ("POST",),
            "/lumitron/overlay/clock": ("PUT",), "/lumitron/overlay/marquee": ("PUT",), "/lumitron/share": ("POST",),
            "/lumitron/update": ("GET", "POST"),
            "/lumitron/recent": ("GET", "DELETE"), "/lumitron/recent/grab": ("POST",),
            "/lumitron/images/open": ("POST",), "/lumitron/images/save": ("POST",),
            "/lumitron/images/copy": ("POST",),
        }
        if path not in routes:
            return 404, {"error": f"no such endpoint {path}"}
        if method not in routes[path]:
            return 405, {"error": f"{path} takes {' / '.join(routes[path])}"}
        try:
            if path == "/lumitron/state":
                hs = getattr(self, "host_updates", None)
                focus = getattr(self, "_ui_focus", {"seq": 0, "tab": None, "scene": None, "toast": None})
                return 200, {
                    **b.get_state(),
                    "host_update": hs.status() if hs is not None else _HOST_UPDATES_OFF,
                    "ui_focus": dict(focus),
                    "marquee": (self.marquee_link_sender.get_state()
                                if getattr(self, "marquee_link_sender", None) is not None else None),
                }
            if path == "/lumitron/health":  # Settings > Panel health: temperature / memory history, restart counts
                return 200, b.get_health()
            if path == "/lumitron/phone-qr":  # Settings > Phone remote: local URL + auth QR code
                return 200, b.get_phone_qr()
            if path == "/lumitron/display":
                if method == "GET":
                    monitors = await asyncio.to_thread(self._list_ddc_monitors)
                    return 200, self._display_config_view(ddc_monitors=monitors)
                return await self._update_display_config(data)
            if path == "/lumitron/display/pair":
                return await self._pair_tv(data)
            if path == "/lumitron/recent":
                if method == "GET":
                    return 200, await asyncio.to_thread(self._get_recent_store().list_view, default_save_dir())
                item_id = data.get("id") or (query.get("id", [""])[0] if query else "")
                if not is_valid_id(item_id):
                    return 400, {"error": 'DELETE {"id": "<recent-id>"}'}
                removed = await asyncio.to_thread(self._get_recent_store().remove, item_id)
                if not removed:
                    return 404, {"error": "recent image not found"}
                view = await asyncio.to_thread(self._get_recent_store().list_view, default_save_dir())
                return 200, {"ok": True, **view}
            if path == "/lumitron/recent/grab":
                return await self.grab_recent_image()
            if path == "/lumitron/images/open":
                return await self.open_image(data)
            if path == "/lumitron/images/save":
                return await self.save_recent_image(data)
            if path == "/lumitron/images/copy":
                return await self.copy_recent_image(data)
            if path == "/lumitron/settings":
                code, body = await b.settings_put(data)
                if code == 200 and getattr(self, "marquee_link_sender", None) is not None:
                    self.marquee_link_sender.notify()
                return code, body
            if path == "/lumitron/overlay/clock":
                return await b.clock_put(data)
            if path == "/lumitron/overlay/marquee":
                code, body = await b.marquee_put(data)
                if code == 200 and getattr(self, "marquee_link_sender", None) is not None:
                    self.marquee_link_sender.notify()
                    body = {**body, "marquee": self.marquee_link_sender.get_state()}
                return code, body
            if path == "/lumitron/share":  # a share code (protocol/SHARECODE.md) -> show_picture
                from .share_cmd import http_share

                return await http_share(b, data)
            if path == "/lumitron/update":
                if method == "GET":
                    view = panel_update_view(b.panel)
                    hs = getattr(self, "host_updates", None)
                    return 200, {**view, "host": hs.status() if hs is not None else _HOST_UPDATES_OFF}
                action = data.get("action", "install")
                if data.get("source") == "host" and action == "settings":
                    on = data.get("check")
                    if not isinstance(on, bool):
                        return 400, {"error": 'POST {"source": "host", "action": "settings", "check": bool}'}
                    if (self.host_updates is not None) == on and self.cfg.updates.check_host == on:
                        hs = self.host_updates
                        return 200, {"ok": True, "host": hs.status() if hs is not None else _HOST_UPDATES_OFF}
                    if self.host_updates is not None and (self.host_updates.installing or self.host_updates._restarting):
                        return 409, {"error": "A PC app update is installing"}
                    self.cfg.updates.check_host = on
                    self.cfg.save()
                    self._set_host_updates(on)
                    logger.info("PC app update checks: %s", "on" if on else "off")
                    hs = self.host_updates
                    return 200, {"ok": True, "host": hs.status() if hs is not None else _HOST_UPDATES_OFF}
                if data.get("source") == "host":
                    hs = getattr(self, "host_updates", None)
                    if hs is None or hs.disabled:
                        return 404, {"error": "PC app updates are off"}
                    if action == "check":
                        return 200, {"ok": True, "host": await hs.check_now()}
                    if action == "schedule":
                        res = await self.update_notifier.schedule("host")
                        return (200 if res.ok else 502), res.to_dict()
                    if action != "install":
                        return 400, {"error": 'POST {"source": "host", "action": "check" | "install" | "schedule"}'}
                    res = await self.update_notifier.apply("host")
                    return (200 if res.ok else 502), res.to_dict()
                if action not in ("check", "install", "dismiss", "settings"):
                    return 400, {"error": 'POST {"action": "check" | "install" | "dismiss" | "settings"}'}
                if action == "settings" and data.get("channel") not in ("stable", "beta"):
                    return 400, {"error": 'POST {"action": "settings", "channel": "stable" | "beta"}'}
                src = getattr(self, "panel_updates", None) or PanelUpdateSource(b)
                notifier = getattr(self, "update_notifier", None)
                if action == "settings":
                    res = await src.set_channel(data["channel"])
                    if res.ok:
                        logger.info("Panel update channel: %s", data["channel"])
                elif action == "install":
                    # usb_ok: the user confirmed updating without the panel's main (Molex) power
                    kw = {"usb_ok": True} if data.get("usb_ok") is True else {}
                    if notifier is not None and notifier.get_source("panel") is not None:
                        res = await notifier.apply("panel", **kw)
                    else:
                        res = await src.apply(**kw)
                elif action == "check":
                    res = await src.check_now()
                else:
                    res = await src.dismiss()
                if res.reason in ("offline", "suspended"):
                    return 503, {"error": res.message, **res.to_dict()}
                if not res.ok:
                    if res.update is not None:
                        return 200, res.to_dict()
                    return 502, {"error": res.message or "update failed", **res.to_dict()}
                return 200, res.to_dict()
            if path == "/lumitron/orientation-preview":
                show, ix, iy, land = data.get("show", True), data.get("invert_x"), data.get("invert_y"), data.get("landscape")
                if (not isinstance(show, bool)
                        or any(v is not None and not isinstance(v, bool) for v in (ix, iy, land))):
                    return 400, {"error": 'POST {"invert_x": bool, "invert_y": bool, "landscape": bool, "show": bool}'}
                return 200, {"ok": True, "preview": b.orientation_preview(show, ix, iy, land)}
            if path == "/lumitron/scenes":
                return 200, b.catalog_view()
            if path == "/lumitron/config":
                if method == "GET":
                    return 200, b.config_get()
                if "config" not in data:
                    return 400, {"error": "PUT {\"config\": {...}, \"base_sha\": \"...\"}"}
                return await b.config_put(data["config"], data.get("base_sha"))
            if path == "/lumitron/select":
                if "overlay" in data and "scene" in data:
                    return 400, {"error": "send either scene or overlay, not both"}
                if "overlay" in data:
                    overlay, show = data.get("overlay"), data.get("show")
                    if not isinstance(overlay, str) or not overlay or not isinstance(show, bool):
                        return 400, {"error": "POST {\"overlay\": name, \"show\": bool}"}
                    res_st = await b.select_overlay(overlay, show)
                    if overlay == "marquee" and getattr(self, "marquee_link_sender", None) is not None:
                        self.marquee_link_sender.notify()
                        res_st = {**res_st, "marquee": self.marquee_link_sender.get_state()}
                    return 200, res_st
                scene = data.get("scene")
                if not isinstance(scene, str) or not scene:
                    return 400, {"error": "POST {\"scene\": name} or {\"overlay\": name, \"show\": bool}"}
                sm = getattr(self, "screen_mirror", None)
                if scene != "screen" and sm is not None and sm.state != "off":
                    await sm.stop()  # an explicit scene pick leaves the screen mirror
                return 200, await b.select_scene(scene)
            if path == "/lumitron/dim":
                if method == "DELETE":
                    b.clear_manual_dim()
                else:
                    level = data.get("level")
                    if isinstance(level, bool) or not isinstance(level, (int, float)) or not 0 <= level <= 1:
                        return 400, {"error": "POST {\"level\": 0..1, \"for_s\": seconds | null}"}
                    b.set_manual_dim(float(level), _for_s(data))
                return 200, b.get_state()
            if path == "/lumitron/ui":
                tab = data.get("tab")
                scene = data.get("scene")
                if tab is not None and tab not in ("scenes", "settings"):
                    return 400, {"error": "tab must be 'scenes' or 'settings'"}
                if scene is not None and (not isinstance(scene, str) or not scene.strip()):
                    return 400, {"error": "scene must be a non-empty string"}
                return await self._open_lumitron_ui(tab=tab, scene=scene)
        except LumitronSuspended as e:
            return 503, {"error": f"panel I/O refused while suspended ({e})"}
        except ConfigUnreadable as e:
            return 409, {"error": f"{e}: fix lumitron.json by hand first"}
        except (ValueError, TypeError) as e:
            return 400, {"error": str(e)}
        except (OSError, asyncio.TimeoutError) as e:
            logger.exception("%s %s failed", method, path)
            return 500, {"error": str(e) or e.__class__.__name__}

    def _list_ddc_monitors(self) -> list[dict[str, str]]:
        """Read-only EDID list of DDC/CI-capable monitors (no VCP bus traffic)."""
        try:
            from .displays.ddcci import enumerate_monitors, selector_for

            found = enumerate_monitors()
            edids = [m.edid for m in found]
            return [
                {
                    "label": " ".join(p for p in (m.edid.manufacturer, m.edid.model or "(unknown)") if p).strip(),
                    "connector": m.edid.connector or "",
                    "selector": selector_for(m.edid, edids),
                }
                for m in found
            ]
        except Exception as e:  # noqa: BLE001
            logger.debug("DDC monitor enumeration skipped: %s", e)
            return []

    def _display_config_view(self, *, ddc_monitors: list[dict[str, str]] | None = None) -> dict[str, Any]:
        cfg = self.cfg
        disp = getattr(self, "display", None)
        out: dict[str, Any] = {
            "active_backend": disp.name if disp is not None else "none",
            "tv_connected": bool(getattr(self, "tv_connected", False)),
            "tv_paired": bool(cfg.client_key_path.exists()),
            "current_app_id": str(getattr(self, "current_app_id", "") or ""),
            "display": {
                "backend": cfg.display.backend,
                "monitor": cfg.display.monitor,
                "profile": cfg.display.profile,
                "ddc_brightness": cfg.display.ddc_brightness,
            },
            "tv": {
                "ip": cfg.tv.ip,
                "mac": cfg.tv.mac,
                "pc_input": cfg.tv.pc_input,
                "use_ssl": bool(cfg.tv.use_ssl),
                "wol_broadcast": cfg.tv.wol_broadcast,
            },
            "power": {
                "wake_on_boot": bool(cfg.power.wake_on_boot),
                "switch_input_on_wake": bool(cfg.power.switch_input_on_wake),
                "power_off_on_suspend": bool(cfg.power.power_off_on_suspend),
                "power_off_on_shutdown": bool(cfg.power.power_off_on_shutdown),
                "input_aware": bool(cfg.power.input_aware),
                "screen_off_on_lock": bool(cfg.power.screen_off_on_lock),
                "idle_screen_off_s": int(cfg.power.idle_screen_off_s),
                "wake_on_pointer_when_off": bool(cfg.power.wake_on_pointer_when_off),
            },
        }
        if ddc_monitors is not None:
            out["ddc_monitors"] = ddc_monitors
        return out

    async def _reload_display_backend(self) -> None:
        """Apply updated [display] / [tv] config live: close old backend, re-wrap dimmer, restart webOS loop."""
        old_display = getattr(self, "display", None)
        if old_display is not None:
            close_fn = getattr(old_display, "close", None)
            if callable(close_fn):
                res = close_fn()
                if inspect.isawaitable(res):
                    await res
        self.display = create_display(self.cfg, transport=self._send_tv_request)
        base_mgr = getattr(self, "_os_display_mgr", None)
        if base_mgr is not None:
            self.display_mgr = wrap_dimmer(self.display, base_mgr)

        task = getattr(self, "_tv_conn_task", None)
        self._tv_conn_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.tv_connected = False
        self.tv_power_on = False
        stop_ev = getattr(self, "_stop_event", None)
        stopping = stop_ev is not None and stop_ev.is_set()
        if self.display.name == "lg_webos" and self.cfg.tv.configured and not stopping:
            self._tv_conn_task = asyncio.create_task(self._tv_connection_loop())

    async def _update_display_config(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """PUT /lumitron/display: validate and save [display], [tv], [power] fields and reload live."""
        cfg = self.cfg
        disp_in = data.get("display")
        tv_in = data.get("tv")
        power_in = data.get("power")
        if disp_in is not None and not isinstance(disp_in, dict):
            return 400, {"error": "display must be an object"}
        if tv_in is not None and not isinstance(tv_in, dict):
            return 400, {"error": "tv must be an object"}
        if power_in is not None and not isinstance(power_in, dict):
            return 400, {"error": "power must be an object"}

        reload_display = False
        restart_idle = False

        if isinstance(disp_in, dict):
            if "backend" in disp_in:
                b = str(disp_in["backend"]).strip().lower()
                if b not in ("auto", "lg_webos", "ddcci", "none"):
                    return 400, {"error": f"unknown display backend {b!r}"}
                if b != cfg.display.backend:
                    cfg.display.backend = b
                    reload_display = True
            if "monitor" in disp_in:
                m = str(disp_in["monitor"]).strip()
                if m != cfg.display.monitor:
                    cfg.display.monitor = m
                    reload_display = True
            if "profile" in disp_in:
                p = str(disp_in["profile"]).strip()
                if p != cfg.display.profile:
                    cfg.display.profile = p
                    reload_display = True
            if "ddc_brightness" in disp_in:
                db = str(disp_in["ddc_brightness"]).strip().lower()
                if db not in ("auto", "on", "off"):
                    return 400, {"error": f"ddc_brightness must be auto, on, or off (got {db!r})"}
                if db != cfg.display.ddc_brightness:
                    cfg.display.ddc_brightness = db
                    reload_display = True

        if isinstance(tv_in, dict):
            for key in ("ip", "mac", "pc_input", "wol_broadcast"):
                if key in tv_in:
                    val = str(tv_in[key]).strip()
                    if key == "wol_broadcast" and not val:
                        val = "255.255.255.255"
                    if getattr(cfg.tv, key) != val:
                        setattr(cfg.tv, key, val)
                        reload_display = True
            if "use_ssl" in tv_in:
                if not isinstance(tv_in["use_ssl"], bool):
                    return 400, {"error": "tv.use_ssl must be a boolean"}
                if cfg.tv.use_ssl != tv_in["use_ssl"]:
                    cfg.tv.use_ssl = tv_in["use_ssl"]
                    reload_display = True

        if isinstance(power_in, dict):
            bool_keys = (
                "wake_on_boot", "switch_input_on_wake", "power_off_on_suspend",
                "power_off_on_shutdown", "input_aware", "screen_off_on_lock",
                "wake_on_pointer_when_off",
            )
            for key in bool_keys:
                if key in power_in:
                    if not isinstance(power_in[key], bool):
                        return 400, {"error": f"power.{key} must be a boolean"}
                    setattr(cfg.power, key, power_in[key])
            if "idle_screen_off_s" in power_in:
                raw_idle = power_in["idle_screen_off_s"]
                if isinstance(raw_idle, bool) or not isinstance(raw_idle, (int, float)) or raw_idle < 0:
                    return 400, {"error": "power.idle_screen_off_s must be a non-negative integer"}
                new_idle = int(raw_idle)
                if new_idle != cfg.power.idle_screen_off_s:
                    cfg.power.idle_screen_off_s = new_idle
                    restart_idle = True

        cfg.save()
        if reload_display:
            await self._reload_display_backend()
        if restart_idle and getattr(self, "os", None) is not None:
            await self._restart_idle_monitor()
        monitors = await asyncio.to_thread(self._list_ddc_monitors)
        return 200, {"ok": True, **self._display_config_view(ddc_monitors=monitors)}

    async def _pair_tv(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /lumitron/display/pair: pair with the LG webOS TV (prompt on TV screen), save key & pc_input."""
        cfg = self.cfg
        if "ip" in data and isinstance(data["ip"], str):
            cfg.tv.ip = data["ip"].strip()
        if "mac" in data and isinstance(data["mac"], str):
            cfg.tv.mac = data["mac"].strip()
        if "use_ssl" in data and isinstance(data["use_ssl"], bool):
            cfg.tv.use_ssl = data["use_ssl"]
        if not cfg.tv.configured:
            return 400, {"error": "Enter the TV's IP address first."}

        model = ""
        client = WebOSClient(cfg.tv, cfg.client_key_path)
        try:
            await client.connect(allow_pairing=True, pairing_timeout_s=60.0)
            try:
                info = await client.get_system_info()
                model = str(info.get("modelName") or "")
            except Exception:
                pass
            try:
                fg = await client.get_foreground_app()
                app_id = str(fg.get("appId") or "")
                if app_id.lower().startswith("com.webos.app.hdmi"):
                    cfg.tv.pc_input = normalize_app_id_to_input(app_id)
            except Exception:
                pass
        except Exception as e:  # noqa: BLE001
            return 502, {"error": f"TV pairing failed: {e}"}
        finally:
            await client.close()

        if cfg.display.backend == "none":
            cfg.display.backend = "auto"
        cfg.save()
        await self._reload_display_backend()
        monitors = await asyncio.to_thread(self._list_ddc_monitors)
        return 200, {
            "ok": True,
            "model": model,
            "pc_input": cfg.tv.pc_input,
            **self._display_config_view(ddc_monitors=monitors),
        }

    def _get_recent_store(self) -> RecentStore:
        store = getattr(self, "recent_store", None)
        if store is None:
            layer = getattr(self, "os", None) or oslayer.current()
            keep = getattr(getattr(self, "cfg", None), "screen", None)
            store = self.recent_store = RecentStore(layer.paths.data_dir, keep=getattr(keep, "recent_keep", 5))
        return store

    def can_grab_screen(self) -> bool:
        """True when the paired panel holds the screen scene lease and the mirror can grab its frame."""
        ctl = getattr(self, "lumitron", None)
        sm = getattr(self, "screen_mirror", None)
        if ctl is None or sm is None:
            return False
        pc = getattr(ctl, "pc", None)
        sc_scene = getattr(pc, "screen_scene", None)
        if not sc_scene or getattr(ctl, "host", None) is None:
            return False
        if getattr(sm, "paused", False) or getattr(sm, "state", "off") in ("starting", "selecting"):
            return False
        keeper = getattr(ctl, "keeper", None)
        sent = keeper.sent.get("scene") if keeper is not None else None
        if sent is None or sent[0] != sc_scene:
            return False
        panel = getattr(ctl, "panel", None)
        if not isinstance(panel, dict) or panel.get("scene") != sc_scene:
            return False
        return True

    async def _capture_recent_after_still(self, host: str) -> None:
        try:
            grabbed = await self.screen_mirror.grab(host)
            if grabbed is None:
                logger.debug("Save on click: worker had no frame for %s", host)
                return
            cols, rows, rgb = grabbed
            await asyncio.to_thread(self._get_recent_store().add, cols, rows, rgb, source="click")
        except Exception as e:  # noqa: BLE001
            logger.warning("Save on click failed: %s", e)

    async def grab_recent_image(self) -> tuple[int, dict[str, Any]]:
        if not self.can_grab_screen():
            return 409, {"error": "the panel is not showing a screen mirror image right now"}
        host = self.lumitron.host
        assert host is not None
        grabbed = await self.screen_mirror.grab(host)
        if grabbed is None:
            return 409, {"error": "no screen mirror frame is available to save"}
        cols, rows, rgb = grabbed
        store = self._get_recent_store()
        existing = await asyncio.to_thread(store.find_matching, cols, rows, rgb)
        if existing is not None:
            view = await asyncio.to_thread(store.list_view, default_save_dir())
            return 200, {"ok": True, "already_saved": True, "item": existing, "recent": view}
        item = await asyncio.to_thread(store.add, cols, rows, rgb, source="save-now")
        view = await asyncio.to_thread(store.list_view, default_save_dir())
        return 200, {"ok": True, "already_saved": False, "item": item, "recent": view}

    async def copy_recent_image(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        recent_id = data.get("recent_id")
        style = str(data.get("style") or "plain10x")
        surprise = bool(data.get("surprise", False))
        if not is_valid_id(recent_id):
            return 400, {"error": "recent_id is required"}
        if style not in ("plain1x", "plain10x", "sendable"):
            return 400, {"error": "style must be 'plain1x', 'plain10x', or 'sendable'"}
        found = await asyncio.to_thread(self._get_recent_store().get_rgb, recent_id)
        if found is None:
            return 404, {"error": "recent image not found"}
        item, rgb = found
        if not item.get("revealed", True):
            return 409, {"error": "show this surprise on the panel before copying it"}
        try:
            png_bytes = await asyncio.to_thread(
                img.render_style, item["w"], item["h"], rgb, style, surprise=surprise
            )
            # For Windows CF_DIB fallback, pass the visible RGB dimensions matching the rendered PNG
            if style == "plain1x":
                rgb_info = (item["w"], item["h"], rgb)
            elif style == "plain10x":
                rgb_info = img.upscale_nn(item["w"], item["h"], rgb, 10)
            else:
                vis = img.gift_art(item["w"], item["h"]) if surprise else rgb
                nw, nh, up = img.upscale_nn(item["w"], item["h"], vis, 10)
                body = img.encode_body(item["w"], item["h"], rgb, surprise=surprise)
                srows, sbytes = img.encode_strip(body, nw)
                rgb_info = (nw, nh + srows, up + sbytes)
            await asyncio.to_thread(image_ops.copy_png_to_clipboard, png_bytes, rgb_info)
        except (img.ImageFileError, ValueError) as e:
            return 400, {"error": str(e)}
        except Exception as e:  # noqa: BLE001
            return 500, {"error": str(e) or "clipboard copy failed"}
        return 200, {"ok": True, "bytes": len(png_bytes)}

    async def save_recent_image(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        recent_id = data.get("recent_id")
        dest = data.get("dest")
        style = str(data.get("style") or "plain10x")
        surprise = bool(data.get("surprise", False))
        if not is_valid_id(recent_id):
            return 400, {"error": "recent_id is required"}
        if not isinstance(dest, str) or not dest.strip():
            return 400, {"error": "dest is required"}
        if style not in ("plain1x", "plain10x", "sendable"):
            return 400, {"error": "style must be 'plain1x', 'plain10x', or 'sendable'"}
        found = await asyncio.to_thread(self._get_recent_store().get_rgb, recent_id)
        if found is None:
            return 404, {"error": "recent image not found"}
        item, rgb = found
        try:
            png_bytes = await asyncio.to_thread(
                img.render_style, item["w"], item["h"], rgb, style, surprise=surprise
            )
            saved = await asyncio.to_thread(image_ops.save_png_atomic, dest, png_bytes)
        except (img.ImageFileError, ValueError) as e:
            return 400, {"error": str(e)}
        except OSError as e:
            return 500, {"error": f"could not save PNG: {e.strerror or e}"}
        return 200, {"ok": True, "path": str(saved), "bytes": len(png_bytes)}

    def _request_ui_focus(
        self, tab: str | None = None, scene: str | None = None, toast: str | None = None
    ) -> None:
        cur = getattr(self, "_ui_focus", None)
        seq = int(cur["seq"]) + 1 if isinstance(cur, dict) else 1
        self._ui_focus = {"seq": seq, "tab": tab, "scene": scene, "toast": toast}

    async def _report_open_error(self, notify: bool, err: str) -> None:
        if not notify:
            return
        self._request_ui_focus(tab="scenes", scene="screen", toast=err)
        try:
            await self._open_lumitron_ui(tab="scenes", scene="screen", record_focus=False)
        except Exception as e:  # noqa: BLE001
            logger.debug("Raise Manager on image open error failed: %s", e)
        await self._send_desktop_notification("Lumitron", err)

    async def _watch_reveal(self, item_id: str, shown_at: float, still_until: float) -> None:
        """Reveal a surprise item only after a fresh panel poll confirms the screen scene and the hold lasts 3 s."""
        ctl = self.lumitron
        sc_scene = ctl.pc.screen_scene
        ctl.request_fresh_poll()
        deadline = time.monotonic() + REVEAL_POLL_TIMEOUT_S
        confirmed = False
        while time.monotonic() < deadline:
            if time.monotonic() >= ctl.still_until or ctl.suspended:
                return
            if (ctl._state_at > shown_at
                    and ctl.panel.get("scene") == sc_scene
                    and not ctl.panel.get("pending")):
                confirmed = True
                break
            await asyncio.sleep(0.1)
        if not confirmed:
            return
        if REVEAL_HOLD_S > 0:
            await asyncio.sleep(REVEAL_HOLD_S)
        if (time.monotonic() < ctl.still_until
                and ctl.still_until >= still_until - 0.1
                and not ctl.suspended
                and ctl.panel.get("scene") == sc_scene
                and not ctl.panel.get("pending")):
            await asyncio.to_thread(self._get_recent_store().mark_revealed, item_id)

    async def open_image(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /lumitron/images/open {path | url | recent_id | clipboard, notify?}."""
        notify = bool(data.get("notify", False))

        async def fail(code: int, msg: str) -> tuple[int, dict[str, Any]]:
            await self._report_open_error(notify, msg)
            return code, {"error": msg}

        ctl = self.lumitron
        if ctl.suspended:
            return await fail(503, "the PC is suspending")
        host, pong = ctl.host, ctl.pong
        if host is None or pong is None:
            return await fail(503, "no panel found yet")

        sources = [k for k in ("path", "url", "recent_id", "clipboard") if data.get(k) not in (None, False)]
        if len(sources) != 1:
            return await fail(400, 'POST {"path": ...} | {"url": ...} | {"recent_id": ...} | {"clipboard": true}')
        src_kind = sources[0]

        from_recent = False
        recent_item: dict[str, Any] | None = None
        surprise = False
        if src_kind == "clipboard":
            try:
                ckind, cval = await asyncio.to_thread(image_ops.read_clipboard_image)
            except (img.ImageFileError, ValueError) as e:
                return await fail(400, str(e))
            if ckind == "share":
                assert isinstance(cval, str)
                from .share_cmd import http_share

                status, body = await http_share(ctl, {"code": cval})
                if status != 200:
                    await self._report_open_error(notify, str(body.get("error") or "could not show picture"))
                return status, body
            if not ctl.pc.screen_scene:
                return await fail(409, "screen scene is not configured on this panel")
            try:
                if ckind == "png":
                    assert isinstance(cval, bytes)
                    dec = await asyncio.to_thread(img.decode_png_bytes, cval, target_size=(pong.cols, pong.rows))
                elif ckind == "path":
                    assert isinstance(cval, str)
                    p = image_ops.resolve_local_path(cval)
                    dec = await asyncio.to_thread(img.read_png_file, p, target_size=(pong.cols, pong.rows))
                else:
                    assert isinstance(cval, str)
                    raw_bytes = await asyncio.to_thread(image_ops.fetch_https_png, cval)
                    dec = await asyncio.to_thread(img.decode_png_bytes, raw_bytes, target_size=(pong.cols, pong.rows))
            except (img.ImageFileError, ValueError) as e:
                return await fail(400, str(e))
            w, h, rgb, surprise = dec.w, dec.h, dec.rgb, dec.surprise
        elif not ctl.pc.screen_scene:
            return await fail(409, "screen scene is not configured on this panel")
        elif src_kind == "recent_id":
            rid = data.get("recent_id")
            if not is_valid_id(rid):
                return await fail(400, "invalid recent_id")
            found = await asyncio.to_thread(self._get_recent_store().get_rgb, rid)
            if found is None:
                return await fail(404, "recent image not found")
            recent_item, rgb = found
            w, h = int(recent_item["w"]), int(recent_item["h"])
            surprise = bool(recent_item.get("surprise", False))
            from_recent = True
        elif src_kind == "path":
            try:
                p = image_ops.resolve_local_path(data["path"])
                dec = await asyncio.to_thread(img.read_png_file, p, target_size=(pong.cols, pong.rows))
            except (img.ImageFileError, ValueError) as e:
                return await fail(400, str(e))
            w, h, rgb, surprise = dec.w, dec.h, dec.rgb, dec.surprise
        else:
            try:
                raw_bytes = await asyncio.to_thread(image_ops.fetch_https_png, data["url"])
                dec = await asyncio.to_thread(img.decode_png_bytes, raw_bytes, target_size=(pong.cols, pong.rows))
            except (img.ImageFileError, ValueError) as e:
                return await fail(400, str(e))
            w, h, rgb, surprise = dec.w, dec.h, dec.rgb, dec.surprise

        try:
            fitted = img.fit_rgb(w, h, rgb, pong.cols, pong.rows)
        except img.ImageFileError as e:
            return await fail(400, str(e))

        if self.get_presence_info()["presence"] in LOCK_IDLE_PRESENCE:
            return await fail(409, "unlock first")

        was_selecting = False

        def _stop_mirror_sync() -> None:
            nonlocal was_selecting
            was_selecting, _ = self.screen_mirror.force_off_sync()

        still_until = ctl.hold_screen_still(_stop_mirror_sync)
        await self.screen_mirror.cleanup_after_force_off(was_selecting)

        try:
            shown = await self.screen_mirror.show(host, pong.cols, pong.rows, fitted)
        except Exception as e:  # noqa: BLE001 - worker startup failure (e.g. missing system python3/numpy)
            ctl.still_until = 0.0
            ctl.kick()
            return await fail(503, f"screen worker could not start: {e}")
        if not shown.get("ok"):
            ctl.still_until = 0.0
            ctl.kick()
            return await fail(502, str(shown.get("error") or "panel did not answer screen scene"))
        shown_at = time.monotonic()

        if not from_recent and ((self.cfg.screen.save_on_click and self.cfg.screen.recent_keep > 0) or surprise):
            recent_item = await asyncio.to_thread(
                self._get_recent_store().add,
                pong.cols,
                pong.rows,
                fitted,
                source="loaded",
                surprise=surprise,
                revealed=not surprise,
            )

        if recent_item is not None and not recent_item.get("revealed", True):
            tasks = getattr(self, "_reveal_tasks", None)
            if tasks is None:
                tasks = self._reveal_tasks = set()
            task = asyncio.create_task(self._watch_reveal(recent_item["id"], shown_at, still_until))
            tasks.add(task)
            task.add_done_callback(tasks.discard)

        if notify or not from_recent:
            try:
                await self._open_lumitron_ui(tab="scenes", scene="screen")
            except Exception as e:  # noqa: BLE001
                logger.debug("Raise Manager after image open failed: %s", e)

        return 200, {
            "ok": True,
            "w": pong.cols,
            "h": pong.rows,
            "surprise": surprise,
            "item": recent_item,
        }

    async def _open_lumitron_ui(
        self, tab: str | None = None, scene: str | None = None, *, record_focus: bool = True
    ) -> tuple[int, dict[str, Any]]:
        """Spawn the Lumitron Manager as a transient user unit (single instance), or raise it."""
        if not LUMITRON_UI_QML.exists():
            return 404, {"error": "the Lumitron Manager window is not installed yet", "path": str(LUMITRON_UI_QML)}
        if record_focus:
            if tab is not None or scene is not None:
                self._request_ui_focus(tab=tab, scene=scene)
            elif isinstance(getattr(self, "_ui_focus", None), dict):
                self._ui_focus["toast"] = None

        extra_args: list[str] = ["--api", f"http://127.0.0.1:{self._http_port()}"]
        if tab:
            extra_args += ["--tab", tab]
        if scene:
            extra_args += ["--scene", scene]

        async def run(*argv: str) -> tuple[int, str]:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
            )
            _, err = await _communicate(proc, 5.0)
            return proc.returncode or 0, err.decode("utf-8", errors="ignore").strip()

        layer = getattr(self, "os", None) or oslayer.current()
        if layer.name != "linux":
            return await self._open_lumitron_ui_process(tab, scene)

        rc, _ = await run("systemctl", "--user", "is-active", "--quiet", LUMITRON_UI_UNIT)
        if rc == 0:
            ok = await self.os.activate_window(LUMITRON_UI_CAPTION)
            return 200, {"ok": True, "action": "activated" if ok else "running", "unit": LUMITRON_UI_UNIT}
        argv = ui.systemd_unit_argv(LUMITRON_UI_UNIT, "manager", extra_args)
        rc, err = await run(*argv)
        if rc != 0:
            return 500, {"error": f"systemd-run failed: {err or rc}", "unit": LUMITRON_UI_UNIT}
        logger.info("Started the Lumitron Manager (%s)", LUMITRON_UI_UNIT)
        return 200, {"ok": True, "action": "spawned", "unit": LUMITRON_UI_UNIT}

    async def _open_lumitron_ui_process(
        self, tab: str | None = None, scene: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        """No systemd (Windows): one Manager process owned by the daemon; raise it if it is still running."""
        if getattr(self, "_ui_lock", None) is None:
            self._ui_lock = asyncio.Lock()
        extra_args: list[str] = ["--api", f"http://127.0.0.1:{self._http_port()}"]
        if tab:
            extra_args += ["--tab", tab]
        if scene:
            extra_args += ["--scene", scene]
        async with self._ui_lock:
            stop_ev = getattr(self, "_stop_event", None)
            if stop_ev is not None and stop_ev.is_set():
                return 503, {"error": "daemon is shutting down"}
            proc = getattr(self, "_ui_proc", None)
            if proc is not None and proc.returncode is None:
                ok = await self.os.activate_window(LUMITRON_UI_CAPTION, pid=proc.pid)
                return 200, {"ok": True, "action": "activated" if ok else "running", "pid": proc.pid}
            argv = ui.qml_argv("manager", extra_args)
            try:
                self._ui_proc = await asyncio.create_subprocess_exec(
                    *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL, **ui.spawn_kwargs(),
                )
            except OSError as e:
                return 500, {"error": f"could not start the Lumitron Manager: {e}"}
            logger.info("Started the Lumitron Manager (pid %s)", self._ui_proc.pid)
            return 200, {"ok": True, "action": "spawned", "pid": self._ui_proc.pid}

    async def _close_lumitron_ui_process(self, timeout_s: float = 2.0) -> None:
        """Windows: the Manager is our child; end it with the daemon (an update must not find its files in use)."""
        if getattr(self, "_ui_lock", None) is None:
            self._ui_lock = asyncio.Lock()
        async with self._ui_lock:
            proc, self._ui_proc = getattr(self, "_ui_proc", None), None
            if proc is None or proc.returncode is not None:
                return
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout_s)
            except TimeoutError:  # before OSError: TimeoutError is one
                try:
                    proc.kill()
                    await asyncio.wait_for(proc.wait(), 1.0)  # TerminateProcess is asynchronous
                except (TimeoutError, ProcessLookupError, OSError):
                    pass
            except (ProcessLookupError, OSError):
                pass

    # --- Linux tray icon (ui/tray.py; Windows has its own in desktop_app.py) ---

    async def _start_tray(self) -> None:
        """Linux: start the tray icon process as the user unit ``lumitron-tray`` unless it already runs (a daemon
        restarted by systemd finds its tray still there). No PySide6 or no systemd: no icon, nothing else lost."""
        layer = getattr(self, "os", None)
        if layer is None or layer.name != "linux" or os.environ.get("LUMITRON_TRAY", "1") == "0":
            return
        try:
            python = await asyncio.to_thread(ui.pyside_python, self.cfg.screen.python)
            if python is None:
                logger.info("Tray icon: no Python with PySide6 found (install the ui extra or the distribution's "
                            "PySide6 for %s); running without one", self.cfg.screen.python)
                return
            proc = await asyncio.create_subprocess_exec(
                "systemctl", "--user", "is-active", "--quiet", ui.TRAY_UNIT,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await _communicate(proc, 5.0)
            if proc.returncode == 0:
                logger.info("Tray icon: %s already running", ui.TRAY_UNIT)
                self._tray_started = True
                return
            for attempt in range(2):  # a restart's old unit may still be going away: one retry
                proc = await asyncio.create_subprocess_exec(
                    *ui.tray_unit_argv(python, self.cfg.corner.http_port),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
                _, err = await _communicate(proc, 5.0)
                if proc.returncode == 0:
                    break
                if attempt:
                    logger.info("Tray icon: systemd-run failed: %s", err.decode("utf-8", errors="ignore").strip())
                    return
                await asyncio.sleep(2.0)
            self._tray_started = True
            logger.info("Tray icon: started %s (%s)", ui.TRAY_UNIT, python)
        except (OSError, asyncio.TimeoutError) as e:
            logger.info("Tray icon: not started (%s)", e)

    async def _stop_tray(self) -> None:
        """The tray goes with the daemon (Quit, or ``systemctl --user stop``)."""
        task = getattr(self, "_tray_task", None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if not getattr(self, "_tray_started", False):
            return
        self._tray_started = False
        try:
            proc = await asyncio.create_subprocess_exec(
                "systemctl", "--user", "stop", "--no-block", ui.TRAY_UNIT,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await _communicate(proc, 3.0)
        except (OSError, asyncio.TimeoutError) as e:
            logger.debug("Stopping the tray icon failed: %s", e)

    # --- OS Setup & Main Lifecycle ---

    async def _setup_os(self) -> None:
        """OS resources (Linux: session + system D-Bus), keep-awake, the lock watch, sleep/shutdown
        events and their delay locks, in that order."""
        await self.os.start()
        self.inhibitor = self.os.keep_awake(self.cfg.corner)
        self.lock_monitor = self.os.lock_monitor()
        await self.lock_monitor.start(self._on_screensaver_active_changed)
        self.power = self.os.power_events()
        await self.power.start(self._on_prepare_for_sleep, self._on_prepare_for_shutdown)
        await self._acquire_sleep_delay_lock()
        await self._acquire_shutdown_delay_lock()
        if self.os.caps.display_state:
            # Windows: display off/on (sleep itself, Modern Standby included, comes through power_events)
            self.display_state = self.os.display_state()
            await self.display_state.start(self._on_display_state)

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        self.os.install_stop_handler(loop, self._stop_event.set)

        await self._setup_os()

        # The HTTP API serves the CLI, the Lumitron Manager and /status too: always on (loopback only)
        try:
            self._http_server = await asyncio.start_server(
                self._handle_http_client,
                "127.0.0.1",
                self.cfg.corner.http_port,
            )
            logger.info("Corner/status HTTP endpoint listening on 127.0.0.1:%d", self.cfg.corner.http_port)
        except OSError as e:
            logger.error("Could not listen on 127.0.0.1:%d: %s", self.cfg.corner.http_port, e)
        if self.cfg.corner.enabled:
            self.os.hot_corner().install(self.cfg.corner, disable_legacy=True)
        else:
            self.os.hot_corner().uninstall()  # turned off while the daemon was down: no script left behind
        self._tray_task = asyncio.create_task(self._start_tray())
        self._reopen_task = asyncio.create_task(self.reopen_manager_after_restart())

        self._tv_conn_task = asyncio.create_task(self._tv_connection_loop())

        if self.cfg.power.wake_on_boot:
            asyncio.create_task(self._wake_tv("startup"))

        self._start_idle_monitor()
        self._start_away_idle_monitor()

        # Mouse streaming follows the `mouse` scene selection (the controller calls this on changes)
        self.lumitron.on_mouse_want = self._set_mouse_streaming
        self.lumitron.on_telemetry_want = self._set_telemetry_streaming
        self.lumitron.on_audio_want = self._set_audio_streaming
        self.lumitron.on_marquee_want = self._set_marquee_streaming
        self.lumitron.on_marquee_sync = self.marquee_link_sender.force_resend
        self.screen_mirror.scope = self._screen_scope

        # If a previous daemon died mid-selection, give Dim Inactive back
        await self.screen_mirror.restore_dim(force=True)

        await self.lumitron.start()
        self._update_task = asyncio.create_task(
            self.update_notifier.run(get_channel=lambda: str(self.lumitron.panel.get("channel") or "stable"))
        )

        logger.info(
            "Lumitron daemon running (tv=%s, pc_input=%r, idle_off=%ds, corner=%s/%s)",
            self.cfg.tv.ip,
            self.cfg.tv.pc_input or "any",
            self.cfg.power.idle_screen_off_s,
            "on" if self.cfg.corner.enabled else "off",
            self.cfg.corner.action,
        )

        await self._stop_event.wait()
        await self.shutdown()

    async def shutdown(self) -> None:
        t0 = time.monotonic()
        try:
            await self._shutdown_steps()
        finally:
            # Always: releases the OS layer (Windows: a WM_ENDSESSION handler waits for this)
            await self.os.close()
            logger.info("Lumitron daemon stopped (shutdown took %.1f s)", time.monotonic() - t0)

    async def _shutdown_steps(self) -> None:
        logger.info("Shutting down the Lumitron daemon...")
        # SIGTERM can beat PrepareForShutdown (or its delay lock may be missing): make sure
        # the panel is on the USB budget before the client goes away.
        if self.lumitron.started and not self.lumitron.suspended and await self._is_system_shutting_down():
            await self.lumitron.on_sleep("shutdown")
        await self.lumitron.stop()
        if getattr(self, "update_notifier", None) is not None:
            self.update_notifier.stop()
        if getattr(self, "_update_task", None) is not None:
            self._update_task.cancel()
        await self.mouse_tracker.stop()
        if getattr(self, "telemetry_sender", None) is not None:
            await self.telemetry_sender.stop()
        if getattr(self, "audio_link_sender", None) is not None:
            await self.audio_link_sender.stop()
        if getattr(self, "marquee_link_sender", None) is not None:
            await self.marquee_link_sender.stop()
        for task in list(getattr(self, "_reveal_tasks", ())):
            task.cancel()
        image_ops.stop_clipboard_helper()
        await self.screen_mirror.shutdown()
        if self._idle_monitor:
            self._idle_monitor.stop()
        if self._idle_task:
            self._idle_task.cancel()
        if getattr(self, "_away_idle_monitor", None):
            self._away_idle_monitor.stop()
        if getattr(self, "_away_idle_task", None):
            self._away_idle_task.cancel()
        if self._lock_timer_task:
            self._lock_timer_task.cancel()
        self._cancel_standby_wake_watch()
        self._cancel_manual_off_wake_watch()
        if self._http_server:
            self._http_server.close()
            await self._http_server.wait_closed()
        setup_svc = getattr(self, "_setup_svc", None)
        setup_task = getattr(setup_svc, "_task", None)
        if setup_task is not None and not setup_task.done():
            setup_task.cancel()
            try:
                await setup_task
            except (asyncio.CancelledError, Exception):
                pass

        await self._hide_corner_popup()
        await self._stop_tray()
        await self._close_lumitron_ui_process()
        await self.display_mgr.restore()
        if self.inhibitor:
            await self.inhibitor.uninhibit()

        if self.cfg.power.power_off_on_shutdown and await self._is_system_shutting_down():
            shutdown_kind = await self._shutdown_type()
            if shutdown_kind in ("reboot", "kexec", "soft-reboot"):
                logger.info("Keeping LG C6 on across %s", shutdown_kind)
            else:
                await self._power_off_tv("shutdown")

        if self._tv_conn_task:
            self._tv_conn_task.cancel()
        if self._tv:
            await self._tv.close()
        try:
            await self.display.close()
        except Exception as e:
            logger.warning("Display backend close failed: %s", e)

        self._release_sleep_delay_lock()
        self._release_shutdown_delay_lock()
        if self.power:
            await self.power.stop()
        if self.lock_monitor:
            await self.lock_monitor.stop()
        if getattr(self, "display_state", None) is not None:
            await self.display_state.stop()
        if hasattr(self.notifier, "stop"):
            self.notifier.stop()
