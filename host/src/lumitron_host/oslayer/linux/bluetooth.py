"""BlueZ + rfkill Bluetooth adapter state and enable/disable toggle."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus

logger = logging.getLogger("lumitron_host.bluetooth")


class BluetoothManager:
    """Queries and toggles Bluetooth power via BlueZ D-Bus + rfkill."""

    def __init__(self, system_bus: MessageBus | None = None):
        self.system_bus = system_bus

    async def _get_bus(self) -> tuple[MessageBus, bool]:
        if self.system_bus is not None:
            return self.system_bus, False
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        return bus, True

    async def _run_rfkill(self, *args: str) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            "rfkill",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        return (
            proc.returncode or 0,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
        )

    async def _get_managed_objects(self, bus: MessageBus) -> dict[str, Any]:
        reply = await bus.call(
            Message(
                destination="org.bluez",
                path="/",
                interface="org.freedesktop.DBus.ObjectManager",
                member="GetManagedObjects",
            )
        )
        if reply and reply.message_type == MessageType.METHOD_RETURN and reply.body:
            objs = reply.body[0]
            if isinstance(objs, dict):
                return objs
        return {}

    async def get_state(self) -> dict[str, Any]:
        """Return Bluetooth availability, powered state, and connected device count."""
        bus: MessageBus | None = None
        owns_bus = False
        try:
            bus, owns_bus = await self._get_bus()
            objs = await self._get_managed_objects(bus)
            adapters: list[dict[str, Any]] = []
            connected_count = 0

            for _path, ifaces in objs.items():
                if not isinstance(ifaces, dict):
                    continue
                if "org.bluez.Adapter1" in ifaces:
                    adapters.append(ifaces["org.bluez.Adapter1"])
                dev = ifaces.get("org.bluez.Device1")
                if isinstance(dev, dict):
                    conn = dev.get("Connected")
                    if conn is not None and bool(getattr(conn, "value", conn)):
                        connected_count += 1

            if adapters:
                enabled = any(
                    bool(getattr(a.get("Powered"), "value", False))
                    for a in adapters
                    if a.get("Powered") is not None
                )
                blocked = any(
                    str(getattr(a.get("PowerState"), "value", "")) == "off-blocked"
                    for a in adapters
                    if a.get("PowerState") is not None
                )
                return {
                    "available": True,
                    "enabled": enabled,
                    "blocked": blocked,
                    "connected_count": connected_count,
                }
        except Exception as e:
            logger.debug("BlueZ D-Bus state query failed: %s", e)
        finally:
            if owns_bus and bus is not None:
                bus.disconnect()

        # Fallback to rfkill if BlueZ D-Bus returned no adapters
        try:
            rc, out, _ = await self._run_rfkill("--json", "list", "bluetooth")
            if rc == 0 and out.strip():
                data = json.loads(out)
                devs = data.get("rfkilldevices", [])
                if devs:
                    blocked = all(
                        d.get("soft") == "blocked" or d.get("hard") == "blocked"
                        for d in devs
                    )
                    return {
                        "available": True,
                        "enabled": not blocked,
                        "blocked": blocked,
                        "connected_count": 0,
                    }
        except Exception as e:
            logger.debug("rfkill Bluetooth query failed: %s", e)

        return {
            "available": False,
            "enabled": False,
            "blocked": False,
            "connected_count": 0,
        }

    async def set_enabled(self, enabled: bool) -> dict[str, Any]:
        """Enable or disable Bluetooth via rfkill + BlueZ Adapter1.Powered."""
        bus: MessageBus | None = None
        owns_bus = False
        try:
            if enabled:
                rc, _, err = await self._run_rfkill("unblock", "bluetooth")
                if rc != 0:
                    logger.warning("rfkill unblock bluetooth failed (%d): %s", rc, err.strip())

            bus, owns_bus = await self._get_bus()
            objs = await self._get_managed_objects(bus)
            adapter_paths = [
                str(path)
                for path, ifaces in objs.items()
                if isinstance(ifaces, dict) and "org.bluez.Adapter1" in ifaces
            ]

            for path in adapter_paths:
                last_err: str | None = None
                attempts = 4 if enabled else 1
                for attempt in range(attempts):
                    reply = await bus.call(
                        Message(
                            destination="org.bluez",
                            path=path,
                            interface="org.freedesktop.DBus.Properties",
                            member="Set",
                            signature="ssv",
                            body=["org.bluez.Adapter1", "Powered", Variant("b", bool(enabled))],
                        )
                    )
                    if reply and reply.message_type == MessageType.METHOD_RETURN:
                        last_err = None
                        break
                    last_err = str(reply.body if reply else "no reply")
                    if enabled and attempt + 1 < attempts:
                        await asyncio.sleep(0.08)
                if last_err:
                    logger.warning("Failed setting Powered=%s on %s: %s", enabled, path, last_err)

            if not enabled:
                rc, _, err = await self._run_rfkill("block", "bluetooth")
                if rc != 0:
                    logger.warning("rfkill block bluetooth failed (%d): %s", rc, err.strip())

            logger.info("Bluetooth %s", "enabled" if enabled else "disabled")
        finally:
            if owns_bus and bus is not None:
                bus.disconnect()

        return await self.get_state()
