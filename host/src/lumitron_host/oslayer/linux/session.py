"""The D-Bus connections the Linux adapters share (one session bus, one system bus per daemon)."""

from __future__ import annotations

from dbus_fast import BusType
from dbus_fast.aio import MessageBus


class LinuxBuses:
    """Lazily connected session + system bus. The system bus negotiates unix fds: logind inhibitor
    locks (sleep/shutdown delay, corner keep-awake) come back as file descriptors."""

    def __init__(self) -> None:
        self.session_bus: MessageBus | None = None
        self.system_bus: MessageBus | None = None

    async def session(self) -> MessageBus:
        if self.session_bus is None:
            self.session_bus = await MessageBus(bus_type=BusType.SESSION).connect()
        return self.session_bus

    async def system(self) -> MessageBus:
        if self.system_bus is None:
            self.system_bus = await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=True).connect()
        return self.system_bus

    def close(self) -> None:
        if self.session_bus is not None:
            self.session_bus.disconnect()
            self.session_bus = None
        if self.system_bus is not None:
            self.system_bus.disconnect()
            self.system_bus = None
