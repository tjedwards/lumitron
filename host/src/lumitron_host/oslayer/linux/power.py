"""systemd-logind sleep / shutdown events and delay inhibitors (moved from daemon.py, unchanged)."""

from __future__ import annotations

import asyncio
import logging
import os
import threading

from dbus_fast import Message, MessageType

from ..base import BoolHandler, DelayKind, DelayLock, PowerEvents
from .session import LinuxBuses

logger = logging.getLogger("lumitron_host.daemon")

DBUS_NAME = "org.freedesktop.DBus"
LOGIND_NAME = "org.freedesktop.login1"
LOGIND_PATH = "/org/freedesktop/login1"
LOGIND_MANAGER = "org.freedesktop.login1.Manager"
LOGIND_SIGNALS = ("PrepareForSleep", "PrepareForShutdown")


def logind_signal(msg: Message, owner: str | None) -> str | None:
    """The member of a genuine logind PrepareForSleep / PrepareForShutdown signal, else None.

    Any local process can emit a signal with logind's interface and path, so only the current
    owner (unique name) of org.freedesktop.login1 is trusted; with no known owner nothing is.
    """
    if (
        owner
        and msg.message_type == MessageType.SIGNAL
        and msg.sender == owner
        and msg.path == LOGIND_PATH
        and msg.interface == LOGIND_MANAGER
        and msg.member in LOGIND_SIGNALS
        and msg.body
    ):
        return msg.member
    return None


def logind_owner_change(msg: Message) -> str | None:
    """logind's new unique name from a NameOwnerChanged signal ("" = gone), or None if not one."""
    if (
        msg.message_type == MessageType.SIGNAL
        and msg.sender == DBUS_NAME
        and msg.path == "/org/freedesktop/DBus"
        and msg.interface == DBUS_NAME
        and msg.member == "NameOwnerChanged"
        and len(msg.body) == 3
        and msg.body[0] == LOGIND_NAME
    ):
        return msg.body[2]
    return None


class FdDelayLock(DelayLock):
    """A logind "delay" inhibitor: closing its fd releases it."""

    def __init__(self, fd: int, what: str):
        self.fd: int | None = fd
        self.what = what
        self._lock = threading.Lock()

    def release(self) -> None:
        with self._lock:
            fd, self.fd = self.fd, None
        if fd is not None:
            try:
                os.close(fd)
                logger.debug("Released systemd %s delay lock", self.what)
            except OSError:
                pass


class LogindPowerEvents(PowerEvents):
    supported = True

    def __init__(self, buses: LinuxBuses | None):
        self.buses = buses
        self._logind_owner: str | None = None
        self._logind_owner_seen = False
        self._on_sleep: BoolHandler | None = None
        self._on_shutdown: BoolHandler | None = None

    @property
    def _bus(self):
        return self.buses.system_bus if self.buses is not None else None

    def _handle_system_msg(self, msg: Message) -> None:
        new_owner = logind_owner_change(msg)
        if new_owner is not None:
            logger.info("logind owner changed: %s -> %s", self._logind_owner, new_owner or "(none)")
            self._logind_owner = new_owner or None
            self._logind_owner_seen = True
            return
        member = logind_signal(msg, self._logind_owner)
        if member == "PrepareForSleep" and self._on_sleep is not None:
            asyncio.create_task(self._on_sleep(bool(msg.body[0])))
        elif member == "PrepareForShutdown" and self._on_shutdown is not None:
            asyncio.create_task(self._on_shutdown(bool(msg.body[0])))
        elif msg.message_type == MessageType.SIGNAL and msg.interface == LOGIND_MANAGER and msg.member in LOGIND_SIGNALS:
            logger.warning("Ignored %s from %s (logind is %s)", msg.member, msg.sender, self._logind_owner)

    async def start(self, on_sleep: BoolHandler, on_shutdown: BoolHandler) -> None:
        """Sleep / shutdown signals power the TV off and on, so trust only logind's current owner:
        track its unique name. The handler goes in first and NameOwnerChanged is matched before
        GetNameOwner, so a logind restart during startup is never missed or overwritten."""
        assert self.buses is not None
        bus = await self.buses.system()
        self._on_sleep, self._on_shutdown = on_sleep, on_shutdown

        def _add_system_match(rule: str):
            return bus.call(
                Message(
                    destination=DBUS_NAME,
                    path="/org/freedesktop/DBus",
                    interface=DBUS_NAME,
                    member="AddMatch",
                    signature="s",
                    body=[rule],
                )
            )

        self._logind_owner = None
        self._logind_owner_seen = False
        bus.add_message_handler(self._handle_system_msg)
        await _add_system_match(
            f"type='signal',sender='{DBUS_NAME}',path='/org/freedesktop/DBus',interface='{DBUS_NAME}',"
            f"member='NameOwnerChanged',arg0='{LOGIND_NAME}'"
        )
        reply = await bus.call(
            Message(
                destination=DBUS_NAME,
                path="/org/freedesktop/DBus",
                interface=DBUS_NAME,
                member="GetNameOwner",
                signature="s",
                body=[LOGIND_NAME],
            )
        )
        if self._logind_owner_seen:
            pass  # a NameOwnerChanged received meanwhile is newer than this reply
        elif reply.message_type == MessageType.METHOD_RETURN and reply.body:
            self._logind_owner = reply.body[0]
        else:
            logger.warning("logind is not on the system bus; ignoring sleep/shutdown signals until it is")
        for member in LOGIND_SIGNALS:
            await _add_system_match(
                f"type='signal',sender='{LOGIND_NAME}',path='{LOGIND_PATH}',"
                f"interface='{LOGIND_MANAGER}',member='{member}'"
            )

    async def stop(self) -> None:
        bus = self._bus
        if bus is not None:
            try:
                bus.remove_message_handler(self._handle_system_msg)
            except Exception:
                pass
        self._on_sleep = self._on_shutdown = None

    async def acquire_delay(self, kind: DelayKind, why: str) -> DelayLock | None:
        """Take a logind delay inhibitor; releasing it (closing its fd) lets the sleep go on."""
        bus = self._bus
        if not bus:
            return None
        try:
            reply = await bus.call(
                Message(
                    destination="org.freedesktop.login1",
                    path="/org/freedesktop/login1",
                    interface="org.freedesktop.login1.Manager",
                    member="Inhibit",
                    signature="ssss",
                    body=[kind, "LG C6 Integration", why, "delay"],
                )
            )
            if reply and reply.message_type == MessageType.METHOD_RETURN and reply.unix_fds:
                fd = int(reply.unix_fds[0])
                logger.debug("Acquired systemd %s delay lock (fd=%d)", kind, fd)
                return FdDelayLock(fd, kind)
        except Exception as e:
            logger.warning("Could not acquire systemd %s delay lock: %s", kind, e)
        return None

    async def is_shutting_down(self) -> bool:
        bus = self._bus
        if not bus:
            return False
        try:
            reply = await bus.call(
                Message(
                    destination="org.freedesktop.login1",
                    path="/org/freedesktop/login1",
                    interface="org.freedesktop.DBus.Properties",
                    member="Get",
                    signature="ss",
                    body=["org.freedesktop.login1.Manager", "PreparingForShutdown"],
                )
            )
            if reply and reply.message_type == MessageType.METHOD_RETURN and reply.body:
                return bool(reply.body[0].value)
        except Exception as e:
            logger.debug("PreparingForShutdown check failed: %s", e)
        return False

    async def shutdown_type(self) -> str | None:
        bus = self._bus
        if not bus:
            return None
        try:
            reply = await bus.call(
                Message(
                    destination="org.freedesktop.login1",
                    path="/org/freedesktop/login1",
                    interface="org.freedesktop.DBus.Properties",
                    member="Get",
                    signature="ss",
                    body=["org.freedesktop.login1.Manager", "PreparingForShutdownWithMetadata"],
                )
            )
            if reply and reply.message_type == MessageType.METHOD_RETURN and reply.body:
                meta = reply.body[0].value
                if isinstance(meta, dict):
                    preparing = meta.get("preparing")
                    if preparing is not None and not getattr(preparing, "value", preparing):
                        return None
                    kind = meta.get("type")
                    if kind is not None:
                        val = getattr(kind, "value", kind)
                        return str(val) if val else None
        except Exception as e:
            logger.debug("PreparingForShutdownWithMetadata check failed: %s", e)
        return None
