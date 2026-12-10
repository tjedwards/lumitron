"""LG webOS display backend: async SSAP WebSocket client, Wake-on-LAN helper and `LGWebOSDisplay`."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import ssl
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import websockets
from websockets.asyncio.client import ClientConnection

from ..config import DEFAULT_CLIENT_KEY_PATH, TVConfig
from .base import Capability, DisplayBase, VolumeState

logger = logging.getLogger("lumitron_host.webos")

REGISTER_PAYLOAD: dict[str, Any] = {
    "forcePairing": False,
    "pairingType": "PROMPT",
    "manifest": {
        "manifestVersion": 1,
        "appVersion": "1.1",
        "signed": {
            "created": "20140509",
            "appId": "com.lge.test",
            "vendorId": "com.lge",
            "localizedAppNames": {
                "": "LG C6 Linux Integration",
            },
            "localizedVendorNames": {
                "": "Lumitron",
            },
            "permissions": [
                "TEST_SECURE",
                "CONTROL_INPUT_TEXT",
                "CONTROL_MOUSE_AND_KEYBOARD",
                "READ_INSTALLED_APPS",
                "READ_LGE_SDX",
                "READ_NOTIFICATIONS",
                "SEARCH",
                "WRITE_SETTINGS",
                "WRITE_NOTIFICATION_ALERT",
                "CONTROL_POWER",
                "READ_CURRENT_CHANNEL",
                "READ_RUNNING_APPS",
                "READ_UPDATE_INFO",
                "UPDATE_FROM_REMOTE_APP",
                "READ_LGE_TV_INPUT_EVENTS",
                "READ_TV_CURRENT_TIME",
            ],
            "serial": "2f930e2d2cfe083771f68e4fe7bb07",
        },
        "permissions": [
            "LAUNCH",
            "LAUNCH_WEBAPP",
            "APP_TO_APP",
            "CLOSE",
            "TEST_OPEN",
            "TEST_PROTECTED",
            "CONTROL_AUDIO",
            "CONTROL_DISPLAY",
            "CONTROL_INPUT_JOYSTICK",
            "CONTROL_INPUT_MEDIA_RECORDING",
            "CONTROL_INPUT_MEDIA_PLAYBACK",
            "CONTROL_INPUT_TV",
            "CONTROL_POWER",
            "READ_APP_STATUS",
            "READ_CURRENT_CHANNEL",
            "READ_INPUT_DEVICE_LIST",
            "READ_NETWORK_STATE",
            "READ_RUNNING_APPS",
            "READ_TV_CHANNEL_LIST",
            "WRITE_NOTIFICATION_TOAST",
            "READ_POWER_STATE",
            "READ_COUNTRY_INFO",
            "READ_SETTINGS",
            "WRITE_SETTINGS",
        ],
    },
}


class WebOSError(RuntimeError):
    """Raised when a webOS command fails."""


def normalize_input_to_app_id(value: str) -> str:
    """Convert 'HDMI_1' / 'hdmi1' / 'com.webos.app.hdmi1' -> 'com.webos.app.hdmi1'."""
    v = value.strip().lower()
    if not v:
        return ""
    if v.startswith("com.webos.app."):
        return v
    v = v.replace("_", "").replace("-", "").replace(" ", "")
    if v.startswith("hdmi"):
        return f"com.webos.app.{v}"
    return v


def normalize_app_id_to_input(value: str) -> str:
    """Convert 'com.webos.app.hdmi1' -> 'HDMI_1'."""
    v = value.strip()
    low = v.lower()
    if low.startswith("com.webos.app.hdmi"):
        num = low.removeprefix("com.webos.app.hdmi")
        if num.isdigit():
            return f"HDMI_{num}"
    if low.startswith("hdmi") and not low.startswith("hdmi_"):
        num = low.removeprefix("hdmi")
        if num.isdigit():
            return f"HDMI_{num}"
    return v.upper() if low.startswith("hdmi") else v


def send_wol(
    mac: str,
    broadcast_ip: str = "255.255.255.255",
    unicast_ip: str | None = None,
    repeats: int = 3,
) -> None:
    """Send Wake-on-LAN magic packets via UDP broadcast (and unicast IP fallback)."""
    mac = (mac or "").strip()
    if not mac:
        logger.warning("Wake-on-LAN skipped: no TV MAC configured ([tv] mac in config.toml)")
        return
    cleaned = mac.replace(":", "").replace("-", "").strip()
    if len(cleaned) != 12:
        raise ValueError(f"Invalid MAC address: {mac!r}")
    mac_bytes = bytes.fromhex(cleaned)
    magic = b"\xff" * 6 + mac_bytes * 16

    targets: list[tuple[str, int]] = [("255.255.255.255", 9), ("255.255.255.255", 7)]
    if broadcast_ip and broadcast_ip != "255.255.255.255":
        targets.insert(0, (broadcast_ip, 9))
        targets.insert(1, (broadcast_ip, 7))
    if unicast_ip:
        targets.append((unicast_ip, 9))

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for _ in range(max(1, repeats)):
            for target in targets:
                try:
                    sock.sendto(magic, target)
                except OSError as e:
                    logger.debug("WoL sendto %s failed: %s", target, e)
    logger.info("Sent Wake-on-LAN magic packets to %s (%s)", mac, broadcast_ip)


def load_client_key(path: Path = DEFAULT_CLIENT_KEY_PATH, ip: str | None = None) -> str | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            if ip and ip in data:
                return str(data[ip])
            if "client_key" in data:
                return str(data["client_key"])
    except Exception as e:
        logger.warning("Failed reading client key %s: %s", path, e)
    return None


def save_client_key(key: str, ip: str, path: Path = DEFAULT_CLIENT_KEY_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, str] = {}
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                data.update({str(k): str(v) for k, v in existing.items()})
        except Exception:
            pass
    data[ip] = key
    data["client_key"] = key
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class WebOSClient:
    """Short-lived or pooled async client for LG webOS SSAP WebSocket API."""

    def __init__(self, tv_cfg: TVConfig, client_key_path: Path = DEFAULT_CLIENT_KEY_PATH):
        self.tv_cfg = tv_cfg
        self.client_key_path = client_key_path
        self._ws: ClientConnection | None = None
        self._msg_id = 0
        self.client_key: str | None = load_client_key(client_key_path, tv_cfg.ip)

    async def __aenter__(self) -> WebOSClient:
        await self.connect()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    def _ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    async def connect(
        self,
        allow_pairing: bool = False,
        pairing_timeout_s: float = 45.0,
        ping_interval: float | None = None,
        ping_timeout: float | None = None,
    ) -> None:
        if not self.tv_cfg.configured:
            raise WebOSError("No TV configured: set [tv] ip and mac in config.toml.")
        if not self.client_key and not allow_pairing:
            raise WebOSError("No client key found. Run `lumitron pair` first.")

        endpoints: list[tuple[str, ssl.SSLContext | None]] = []
        if self.tv_cfg.use_ssl:
            endpoints.append((f"wss://{self.tv_cfg.ip}:3001", self._ssl_context()))
            endpoints.append((f"ws://{self.tv_cfg.ip}:3000", None))
        else:
            endpoints.append((f"ws://{self.tv_cfg.ip}:3000", None))
            endpoints.append((f"wss://{self.tv_cfg.ip}:3001", self._ssl_context()))

        last_err: Exception | None = None
        for uri, ssl_ctx in endpoints:
            try:
                self._ws = await websockets.connect(
                    uri,
                    ssl=ssl_ctx,
                    ping_interval=ping_interval,
                    ping_timeout=ping_timeout,
                    open_timeout=self.tv_cfg.connect_timeout_s,
                    close_timeout=2.0,
                )
                logger.debug("Connected to %s", uri)
                break
            except Exception as e:
                last_err = e
                logger.debug("Connection to %s failed: %s", uri, e)

        if self._ws is None:
            raise WebOSError(f"Could not connect to LG TV at {self.tv_cfg.ip}: {last_err}")

        await self._register(allow_pairing=allow_pairing, pairing_timeout_s=pairing_timeout_s)

    async def _register(self, allow_pairing: bool, pairing_timeout_s: float) -> None:
        assert self._ws is not None
        payload = json.loads(json.dumps(REGISTER_PAYLOAD))
        if self.client_key:
            payload["client-key"] = self.client_key

        await self._ws.send(json.dumps({
            "type": "register",
            "id": "register_0",
            "payload": payload,
        }))

        timeout = pairing_timeout_s if allow_pairing else max(6.0, self.tv_cfg.connect_timeout_s + 2.0)
        deadline = asyncio.get_running_loop().time() + timeout

        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise WebOSError("Timed out waiting for TV registration/pairing acceptance")

            raw = await asyncio.wait_for(self._ws.recv(), timeout=remaining)
            msg = json.loads(raw)
            mtype = msg.get("type")

            if mtype == "registered":
                key = msg.get("payload", {}).get("client-key")
                if key:
                    self.client_key = str(key)
                    save_client_key(self.client_key, self.tv_cfg.ip, self.client_key_path)
                logger.debug("Registered with LG TV")
                return

            if mtype == "response" and msg.get("payload", {}).get("pairingType") == "PROMPT":
                if not allow_pairing:
                    raise WebOSError("TV requested pairing prompt. Run `lumitron pair` to accept on screen.")
                logger.info("Pairing prompt shown on LG C6 — please accept with the remote.")
                continue

            if mtype == "error":
                raise WebOSError(f"TV registration error: {msg.get('error') or msg}")

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    @property
    def connected(self) -> bool:
        return self._ws is not None and self._ws.close_code is None

    async def send_command_nowait(self, uri: str, payload: dict[str, Any] | None = None) -> str:
        """Write a single SSAP request frame immediately over an open WebSocket."""
        if self._ws is None:
            raise WebOSError("Not connected")
        self._msg_id += 1
        req_id = f"req_{self._msg_id}"
        message: dict[str, Any] = {
            "id": req_id,
            "type": "request",
            "uri": uri,
        }
        if payload is not None:
            message["payload"] = payload
        await self._ws.send(json.dumps(message))
        return req_id

    async def subscribe(self, uri: str, payload: dict[str, Any] | None = None) -> str:
        """Subscribe to a webOS SSAP stream on an open WebSocket."""
        if self._ws is None:
            raise WebOSError("Not connected")
        self._msg_id += 1
        req_id = f"sub_{self._msg_id}"
        message: dict[str, Any] = {
            "id": req_id,
            "type": "subscribe",
            "uri": uri,
        }
        if payload is not None:
            message["payload"] = payload
        await self._ws.send(json.dumps(message))
        return req_id

    async def recv_message(self, timeout_s: float | None = None) -> dict[str, Any]:
        if self._ws is None:
            raise WebOSError("Not connected")
        if timeout_s is None:
            raw = await self._ws.recv()
        else:
            raw = await asyncio.wait_for(self._ws.recv(), timeout=timeout_s)
        return dict(json.loads(raw))

    async def request(self, uri: str, payload: dict[str, Any] | None = None, timeout_s: float = 5.0) -> dict[str, Any]:
        if self._ws is None:
            raise WebOSError("Not connected")

        self._msg_id += 1
        req_id = f"req_{self._msg_id}"
        message: dict[str, Any] = {
            "id": req_id,
            "type": "request",
            "uri": uri,
        }
        if payload is not None:
            message["payload"] = payload

        await self._ws.send(json.dumps(message))
        deadline = asyncio.get_running_loop().time() + timeout_s

        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise WebOSError(f"Timed out waiting for response to {uri}")

            raw = await asyncio.wait_for(self._ws.recv(), timeout=remaining)
            msg = json.loads(raw)
            if msg.get("id") != req_id:
                continue
            if msg.get("type") == "error":
                raise WebOSError(f"{uri} error: {msg.get('error') or msg}")
            return dict(msg.get("payload", {}))

    # --- High-level TV controls ---

    async def get_power_state(self) -> dict[str, Any]:
        return await self.request("ssap://com.webos.service.tvpower/power/getPowerState")

    async def turn_screen_off(self) -> dict[str, Any]:
        return await self.request(
            "ssap://com.webos.service.tvpower/power/turnOffScreen",
            {"standbyMode": "active"},
        )

    async def turn_screen_on(self) -> dict[str, Any]:
        return await self.request(
            "ssap://com.webos.service.tvpower/power/turnOnScreen",
            {"standbyMode": "active"},
        )

    async def power_off(self) -> dict[str, Any]:
        return await self.request("ssap://system/turnOff")

    async def get_foreground_app(self) -> dict[str, Any]:
        return await self.request("ssap://com.webos.applicationManager/getForegroundAppInfo")

    async def get_inputs(self) -> list[dict[str, Any]]:
        res = await self.request("ssap://tv/getExternalInputList")
        return list(res.get("devices", []))

    async def switch_input(self, input_id: str) -> dict[str, Any]:
        normalized = normalize_app_id_to_input(input_id)
        return await self.request("ssap://tv/switchInput", {"inputId": normalized})

    async def get_volume(self) -> dict[str, Any]:
        res = await self.request("ssap://audio/getVolume")
        vs = res.get("volumeStatus") if isinstance(res.get("volumeStatus"), dict) else res
        return {
            "volume": vs.get("volume"),
            "muted": vs.get("muteStatus", vs.get("muted")),
            "soundOutput": vs.get("soundOutput"),
            "raw": res,
        }

    async def set_volume(self, volume: int) -> dict[str, Any]:
        clamped = max(0, min(100, int(volume)))
        return await self.request("ssap://audio/setVolume", {"volume": clamped})

    async def set_mute(self, mute: bool) -> dict[str, Any]:
        return await self.request("ssap://audio/setMute", {"mute": bool(mute)})

    async def toast(self, message: str) -> dict[str, Any]:
        return await self.request("ssap://system.notifications/createToast", {"message": message})

    async def get_system_info(self) -> dict[str, Any]:
        return await self.request("ssap://system/getSystemInfo")

    async def is_pc_input_active(self, pc_input: str | None = None) -> tuple[bool, str]:
        """Return (matches, current_app_id). If pc_input is empty, always matches."""
        target = normalize_input_to_app_id(pc_input if pc_input is not None else self.tv_cfg.pc_input)
        fg = await self.get_foreground_app()
        current = str(fg.get("appId", ""))
        if not target:
            return True, current
        return current.lower() == target.lower(), current


# Power states / transitions in which the TV still answers webOS but is on its way down (or in
# network standby): it must not be mistaken for awake, or a wake sent mid-shutdown is lost.
_DOWN_STATES = {"Active Standby", "Suspend", "Power Off"}
_DOWN_MARKERS = ("Power Off", "Suspend", "Active Standby")


def tv_power_going_down(state: dict[str, Any]) -> bool:
    st = str(state.get("state") or "")
    proc = str(state.get("processing") or "")
    return st in _DOWN_STATES or any(m in proc for m in _DOWN_MARKERS)


class _StillPoweringDown(Exception):
    pass


async def wake_and_wait(
    tv_cfg: TVConfig,
    client_key_path: Path = DEFAULT_CLIENT_KEY_PATH,
    switch_input: bool = True,
    max_wait_s: float = 20.0,
) -> bool:
    """Send WoL packets rapidly in parallel with probing webOS until TV responds."""
    if not tv_cfg.configured:
        return False
    deadline = asyncio.get_running_loop().time() + max_wait_s
    woke = asyncio.Event()

    async def _wol_spammer() -> None:
        while not woke.is_set() and asyncio.get_running_loop().time() < deadline:
            send_wol(tv_cfg.mac, tv_cfg.wol_broadcast, unicast_ip=tv_cfg.ip, repeats=2)
            try:
                await asyncio.wait_for(woke.wait(), timeout=0.4)
            except TimeoutError:
                pass

    wol_task = asyncio.create_task(_wol_spammer())
    probe_cfg = TVConfig(
        ip=tv_cfg.ip,
        mac=tv_cfg.mac,
        pc_input=tv_cfg.pc_input,
        use_ssl=tv_cfg.use_ssl,
        connect_timeout_s=min(1.5, tv_cfg.connect_timeout_s),
        wol_broadcast=tv_cfg.wol_broadcast,
    )

    noted_down = False
    try:
        while asyncio.get_running_loop().time() < deadline:
            try:
                async with WebOSClient(probe_cfg, client_key_path) as tv:
                    try:
                        state = await tv.get_power_state()
                    except Exception as e:
                        logger.debug("power state check after wake: %s", e)
                        state = {}
                    if tv_power_going_down(state):
                        # Reachable but shutting down: keep the WoL going until it is fully
                        # off and then back on.
                        if not noted_down:
                            logger.info("TV still powering down (%s); will wake it once it is off", state)
                            noted_down = True
                        raise _StillPoweringDown
                    woke.set()
                    try:
                        if state.get("state") == "Screen Off":
                            await tv.turn_screen_on()
                    except Exception as e:
                        logger.debug("turn_screen_on check after wake: %s", e)

                    if switch_input and tv_cfg.pc_input:
                        matches, current = await tv.is_pc_input_active()
                        if not matches:
                            logger.info("Switching TV input from %s to %s", current, tv_cfg.pc_input)
                            await tv.switch_input(tv_cfg.pc_input)
                    return True
            except Exception:
                await asyncio.sleep(0.35)
    finally:
        woke.set()
        wol_task.cancel()
        try:
            await wol_task
        except asyncio.CancelledError:
            pass

    logger.warning("TV at %s did not become reachable within %.1fs after WoL", tv_cfg.ip, max_wait_s)
    return False


# --- Display backend ---------------------------------------------------------------------------------------------

Transport = Callable[..., Awaitable[dict[str, Any]]]
"""async (uri, payload=None, timeout_s=...) -> response payload. The daemon injects its persistent-socket sender."""

LG_WEBOS_CAPABILITIES = frozenset({
    Capability.PANEL_BLANK,
    Capability.STANDBY,
    Capability.WAKE_WOL,
    Capability.INPUT_READ,
    Capability.INPUT_SWITCH,
    Capability.VOLUME,
    Capability.NOTIFY,
})
# No BRIGHTNESS: today's code never sets OLED light over webOS (desktop dimming goes through KDE). Adding it is a
# behaviour change for later.


class LGWebOSDisplay(DisplayBase):
    """LG webOS TV (tested on the C6) as a `Display`; same SSAP calls and payloads as before the split.

    Without `[tv] ip` it declares no capabilities, so callers skip every TV path (and never fall back to blacking
    out the desktop). Transport errors propagate unchanged: the daemon relies on them (webOS 26 "401" fallback,
    no-ack turnOff).
    """

    name = "lg_webos"
    SUPPORTED_CAPABILITIES = LG_WEBOS_CAPABILITIES

    def __init__(
        self,
        tv_cfg: TVConfig,
        client_key_path: Path = DEFAULT_CLIENT_KEY_PATH,
        transport: Transport | None = None,
    ) -> None:
        self.tv_cfg = tv_cfg
        self.client_key_path = client_key_path
        self._transport = transport
        self.capabilities = LG_WEBOS_CAPABILITIES if tv_cfg.configured else frozenset()

    async def _request(self, uri: str, payload: dict[str, Any] | None = None, timeout_s: float = 3.0) -> dict[str, Any]:
        if self._transport is not None:
            return await self._transport(uri, payload, timeout_s=timeout_s)
        async with WebOSClient(self.tv_cfg, self.client_key_path) as tv:
            return await tv.request(uri, payload, timeout_s=timeout_s)

    async def panel_off(self, timeout_s: float = 3.0) -> None:
        await self._request(
            "ssap://com.webos.service.tvpower/power/turnOffScreen", {"standbyMode": "active"}, timeout_s=timeout_s
        )

    async def panel_on(self, timeout_s: float = 3.0) -> None:
        await self._request(
            "ssap://com.webos.service.tvpower/power/turnOnScreen", {"standbyMode": "active"}, timeout_s=timeout_s
        )

    async def standby(self, timeout_s: float = 1.5) -> None:
        await self._request("ssap://system/turnOff", timeout_s=timeout_s)

    async def wake(self, *, switch_input: bool = True, max_wait_s: float = 20.0) -> bool:
        return await wake_and_wait(
            self.tv_cfg, self.client_key_path, switch_input=switch_input, max_wait_s=max_wait_s
        )

    async def get_input(self, timeout_s: float = 2.0) -> str:
        """Backend-native id of the foreground app/input (webOS appId, e.g. 'com.webos.app.hdmi1')."""
        fg = await self._request("ssap://com.webos.applicationManager/getForegroundAppInfo", timeout_s=timeout_s)
        return str(fg.get("appId", ""))

    async def switch_input(self, input_id: str, timeout_s: float = 3.0) -> None:
        await self._request(
            "ssap://tv/switchInput", {"inputId": normalize_app_id_to_input(input_id)}, timeout_s=timeout_s
        )

    async def get_volume(self, timeout_s: float = 3.0) -> VolumeState:
        res = await self._request("ssap://audio/getVolume", timeout_s=timeout_s)
        vs = res.get("volumeStatus") if isinstance(res.get("volumeStatus"), dict) else res
        return {
            "volume": vs.get("volume"),
            "muted": vs.get("muteStatus", vs.get("muted")),
            "soundOutput": vs.get("soundOutput"),
            "raw": res,
        }

    async def set_volume(self, level: int, timeout_s: float = 2.0) -> None:
        await self._request("ssap://audio/setVolume", {"volume": max(0, min(100, int(level)))}, timeout_s=timeout_s)

    async def set_mute(self, muted: bool, timeout_s: float = 2.0) -> None:
        await self._request("ssap://audio/setMute", {"mute": bool(muted)}, timeout_s=timeout_s)

    async def notify(self, message: str, timeout_s: float = 3.0) -> None:
        await self._request("ssap://system.notifications/createToast", {"message": message}, timeout_s=timeout_s)
