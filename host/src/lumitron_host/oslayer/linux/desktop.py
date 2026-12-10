"""Session-bus adapters: screen lock (org.freedesktop.ScreenSaver), notifications, KWin hot corner."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from dbus_fast import Message, MessageType

from ..base import BoolHandler, HotCorner, Notifier, ScreenLockMonitor
from .session import LinuxBuses

if TYPE_CHECKING:
    from ...config import CornerConfig

logger = logging.getLogger("lumitron_host.daemon")


class ScreenSaverLockMonitor(ScreenLockMonitor):
    """KDE's screen locker reports through org.freedesktop.ScreenSaver.ActiveChanged."""

    supported = True

    def __init__(self, buses: LinuxBuses):
        self.buses = buses
        self._on_change: BoolHandler | None = None

    def _on_session_msg(self, msg: Message) -> None:
        if (
            self._on_change is not None
            and msg.message_type == MessageType.SIGNAL
            and msg.interface == "org.freedesktop.ScreenSaver"
            and msg.member == "ActiveChanged"
            and msg.body
        ):
            asyncio.create_task(self._on_change(bool(msg.body[0])))

    async def start(self, on_change: BoolHandler) -> None:
        bus = await self.buses.session()
        self._on_change = on_change
        await bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="AddMatch",
                signature="s",
                body=["type='signal',interface='org.freedesktop.ScreenSaver',member='ActiveChanged'"],
            )
        )
        bus.add_message_handler(self._on_session_msg)

    async def stop(self) -> None:
        bus = self.buses.session_bus
        if bus is not None:
            try:
                bus.remove_message_handler(self._on_session_msg)
            except Exception:
                pass
        self._on_change = None


class FreedesktopNotifier(Notifier):
    """org.freedesktop.Notifications on the daemon's session bus (never connects one itself)."""

    def __init__(self, buses: LinuxBuses):
        self.buses = buses

    async def notify(self, title: str, body: str) -> bool:
        bus = self.buses.session_bus
        if bus is not None:
            try:
                await bus.call(
                    Message(
                        destination="org.freedesktop.Notifications",
                        path="/org/freedesktop/Notifications",
                        interface="org.freedesktop.Notifications",
                        member="Notify",
                        signature="susssasa{sv}i",
                        body=["LG C6", 0, "video-display", title, body, [], {}, 5000],
                    )
                )
            except Exception as e:
                logger.debug("Desktop notification failed: %s", e)
        return True  # the desktop channel exists on Linux (unchanged /alert "channels")


class KWinHotCorner(HotCorner):
    def install(self, cfg: CornerConfig, disable_legacy: bool = True) -> None:
        from .kde import install_kwin_corner_script

        install_kwin_corner_script(cfg, disable_legacy=disable_legacy)
