"""Session-bus adapters: screen lock (org.freedesktop.ScreenSaver), notifications, KWin hot corner."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from dbus_fast import Message, MessageType

from ..base import ActionCallback, BoolHandler, HotCorner, Notifier, ScreenLockMonitor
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
        self._callbacks: dict[int, ActionCallback] = {}
        self._listening_bus: Any = None

    def _on_session_msg(self, msg: Message) -> None:
        if (
            msg.message_type != MessageType.SIGNAL
            or msg.interface != "org.freedesktop.Notifications"
            or not msg.body
        ):
            return
        nid = msg.body[0]
        if msg.member == "ActionInvoked" and len(msg.body) >= 2:
            cb = self._callbacks.pop(nid, None)
            if cb is not None:
                action_id = str(msg.body[1])
                try:
                    res = cb(action_id)
                    if inspect.isawaitable(res):
                        asyncio.create_task(res)
                except Exception as e:
                    logger.debug("Notification action callback failed: %s", e)
        elif msg.member == "NotificationClosed":
            self._callbacks.pop(nid, None)

    async def _ensure_listener(self, bus: Any) -> None:
        if self._listening_bus is bus:
            return
        if self._listening_bus is not None:
            try:
                self._listening_bus.remove_message_handler(self._on_session_msg)
            except Exception:
                pass
        for member in ("ActionInvoked", "NotificationClosed"):
            await bus.call(
                Message(
                    destination="org.freedesktop.DBus",
                    path="/org/freedesktop/DBus",
                    interface="org.freedesktop.DBus",
                    member="AddMatch",
                    signature="s",
                    body=[f"type='signal',interface='org.freedesktop.Notifications',member='{member}'"],
                )
            )
        bus.add_message_handler(self._on_session_msg)
        self._listening_bus = bus

    def stop(self) -> None:
        if self._listening_bus is not None:
            try:
                self._listening_bus.remove_message_handler(self._on_session_msg)
            except Exception:
                pass
            self._listening_bus = None
        self._callbacks.clear()

    async def notify(
        self,
        title: str,
        body: str,
        actions: Sequence[tuple[str, str]] | None = None,
        on_action: ActionCallback | None = None,
    ) -> bool:
        bus = self.buses.session_bus
        if bus is not None:
            flat_actions: list[str] = []
            for aid, label in actions or ():
                flat_actions.extend((str(aid), str(label)))
            try:
                if flat_actions and on_action is not None:
                    await self._ensure_listener(bus)
                reply = await bus.call(
                    Message(
                        destination="org.freedesktop.Notifications",
                        path="/org/freedesktop/Notifications",
                        interface="org.freedesktop.Notifications",
                        member="Notify",
                        signature="susssasa{sv}i",
                        body=[
                            "Lumitron" if flat_actions else "LG C6",
                            0,
                            "video-display",
                            title,
                            body,
                            flat_actions,
                            {},
                            15000 if flat_actions else 5000,
                        ],
                    )
                )
                if (
                    flat_actions
                    and on_action is not None
                    and reply is not None
                    and getattr(reply, "message_type", None) == MessageType.METHOD_RETURN
                    and getattr(reply, "body", None)
                ):
                    nid = int(reply.body[0])
                    if len(self._callbacks) >= 64:
                        self._callbacks.pop(next(iter(self._callbacks)))
                    self._callbacks[nid] = on_action
            except Exception as e:
                logger.debug("Desktop notification failed: %s", e)
        return True  # the desktop channel exists on Linux (unchanged /alert "channels")


class KWinHotCorner(HotCorner):
    def install(self, cfg: CornerConfig, disable_legacy: bool = True) -> None:
        from .kde import install_kwin_corner_script

        install_kwin_corner_script(cfg, disable_legacy=disable_legacy)
