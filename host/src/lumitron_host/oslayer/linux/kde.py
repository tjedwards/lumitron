"""KDE Plasma Wayland helpers: kscreen-doctor dimming, D-Bus power inhibition, and KWin corner script."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
from pathlib import Path

from dbus_fast import BusType, Message, MessageType
from dbus_fast.aio import MessageBus

from ...config import CornerConfig

logger = logging.getLogger("lumitron_host.kde")

KWIN_SCRIPT_ID = "lumitron-corner"
KWIN_SCRIPT_DIR = Path.home() / ".local" / "share" / "kwin" / "scripts" / KWIN_SCRIPT_ID
KWIN_RAISE_ID = "lumitron-raise"


async def _qdbus_kwin(*args: str, timeout: float = 3.0) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "qdbus6", "org.kde.KWin", "/Scripting", *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        raise
    return proc.returncode or 0, out.decode("utf-8", errors="ignore").strip()


async def activate_window_by_caption(caption: str) -> bool:
    """Raise + focus the first window whose caption starts with ``caption`` (one-shot KWin script).

    A normal Wayland client cannot raise itself; KWin can. Returns False if KWin is not reachable.
    """
    from ...config import CONFIG_DIR

    js = (
        "(function () {\n"
        f"  var want = {json.dumps(caption)};\n"
        "  var ws = workspace.windowList ? workspace.windowList() : workspace.clientList();\n"
        "  for (var i = 0; i < ws.length; i++) {\n"
        "    var w = ws[i];\n"
        "    if (w && typeof w.caption === 'string' && w.caption.indexOf(want) === 0) {\n"
        "      if (w.minimized) w.minimized = false;\n"
        "      if ('activeWindow' in workspace) workspace.activeWindow = w; else workspace.activeClient = w;\n"
        "      break;\n"
        "    }\n"
        "  }\n"
        "})();\n"
    )
    try:
        import hashlib

        path = CONFIG_DIR / "kwin" / f"raise-{hashlib.sha1(js.encode('utf-8')).hexdigest()[:10]}.js"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(js, encoding="utf-8")
        await _qdbus_kwin("org.kde.kwin.Scripting.unloadScript", KWIN_RAISE_ID)
        rc, _ = await _qdbus_kwin("org.kde.kwin.Scripting.loadScript", str(path), KWIN_RAISE_ID)
        if rc != 0:
            return False
        await _qdbus_kwin("org.kde.kwin.Scripting.start")
        await asyncio.sleep(0.5)
        await _qdbus_kwin("org.kde.kwin.Scripting.unloadScript", KWIN_RAISE_ID)
        return True
    except (OSError, asyncio.TimeoutError) as e:
        logger.warning("Could not activate %r via KWin: %s", caption, e)
        return False


SB_SERVICE = "org.kde.ScreenBrightness"
SB_PATH = "/org/kde/ScreenBrightness"
SB_IFACE = "org.kde.ScreenBrightness"
SB_DISPLAY_IFACE = "org.kde.ScreenBrightness.Display"
SB_SUPPRESS_INDICATOR = 0x1


class DisplayManager:
    """KDE display brightness and corner dimming.

    `dim_percent` is the absolute brightness level wanted while parked (0-100, the same scale
    as KDE's brightness). KWin's `dimming` multiplies on top of the user's normal brightness,
    so the factor applied is dim_percent / normal. Normal brightness is read from
    kscreen-doctor and set through PowerDevil (org.kde.ScreenBrightness), so the Plasma
    brightness applet and keys stay in sync.
    """

    def __init__(self, dim_percent: int = 30):
        self.dim_percent = max(0, min(100, int(dim_percent)))
        self.is_dimmed = False
        # Panel blanked to true black (webOS turnOffScreen fallback): dimming 0 regardless.
        self.blacked_out = False
        self.normal_pct: int | None = None
        self._bus: MessageBus | None = None

    def dimming_factor(self) -> int:
        if self.blacked_out:
            return 0
        normal = self.normal_pct
        if not normal:
            return self.dim_percent  # normal unknown: treat the level as the factor
        return max(0, min(100, round(100 * self.dim_percent / normal)))

    def _note_brightness(self, out: dict) -> None:
        bright = out.get("brightness")
        if bright is not None:
            try:
                self.normal_pct = max(0, min(100, round(float(bright) * 100)))
            except (TypeError, ValueError):
                pass

    async def get_enabled_outputs(self) -> list[str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                "kscreen-doctor", "-j",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                data = json.loads(stdout.decode("utf-8", errors="replace"))
                enabled = [
                    out for out in data.get("outputs", [])
                    if out.get("connected", True) and out.get("enabled", True)
                ]
                outputs = [str(out["name"]) for out in enabled]
                if enabled:
                    self._note_brightness(enabled[0])
                if outputs:
                    return outputs
        except Exception as e:
            logger.warning("Failed querying outputs from kscreen-doctor: %s", e)
        return ["HDMI-A-1"]

    async def get_display_info(self) -> dict[str, object]:
        """Return resolution, refresh rate, HDR, and brightness for the primary output."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "kscreen-doctor", "-j",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                data = json.loads(stdout.decode("utf-8", errors="replace"))
                for out in data.get("outputs", []):
                    if out.get("connected", True) and out.get("enabled", True):
                        cur_id = out.get("currentModeId")
                        mode = next((m for m in out.get("modes", []) if m.get("id") == cur_id), {})
                        mode_name = str(mode.get("name", ""))
                        size = mode.get("size", {})
                        w = size.get("width")
                        h = size.get("height")
                        res_label = "4K" if (w == 3840 and h == 2160) else (f"{w}x{h}" if w and h else mode_name)
                        refresh = mode.get("refreshRate")
                        if refresh is None and "@" in mode_name:
                            try:
                                refresh = float(mode_name.split("@", 1)[1])
                            except ValueError:
                                refresh = None
                        bright = out.get("brightness")
                        self._note_brightness(out)
                        return {
                            "name": str(out.get("name", "HDMI-A-1")),
                            "resolution": res_label,
                            "refresh_hz": round(float(refresh)) if refresh is not None else None,
                            "hdr": bool(out.get("hdr", False)),
                            "brightness_pct": round(float(bright) * 100) if bright is not None else None,
                            "scale": out.get("scale"),
                        }
        except Exception as e:
            logger.debug("Failed reading display info from kscreen-doctor: %s", e)
        return {}

    async def _apply_dimming(self) -> bool:
        outputs = await self.get_enabled_outputs()  # also refreshes normal_pct
        factor = self.dimming_factor()
        args = ["kscreen-doctor", *[f"output.{name}.dimming.{factor}" for name in outputs]]
        logger.info(
            "Dimming displays to level %d%% (normal %s%%, factor %d%%): %s",
            0 if self.blacked_out else self.dim_percent, self.normal_pct, factor, outputs,
        )
        try:
            proc = await asyncio.create_subprocess_exec(*args)
            await proc.wait()
            return True
        except Exception as e:
            logger.error("Failed to dim displays: %s", e)
            return False

    async def dim(self) -> None:
        if self.is_dimmed:
            return
        if await self._apply_dimming():
            self.is_dimmed = True

    async def blackout(self) -> None:
        """Dimming 0: pure #000000, every OLED pixel off. Lifted by restore()."""
        self.blacked_out = True
        self.is_dimmed = True
        await self._apply_dimming()

    async def set_dim_percent(self, percent: int) -> None:
        self.dim_percent = max(0, min(100, int(percent)))
        if self.is_dimmed:
            await self._apply_dimming()

    async def _sb_bus(self) -> MessageBus:
        if self._bus is None or not self._bus.connected:
            self._bus = await MessageBus(bus_type=BusType.SESSION).connect()
        return self._bus

    async def _sb_call(self, path: str, interface: str, member: str, signature: str = "", body: list | None = None) -> list:
        bus = await self._sb_bus()
        reply = await bus.call(Message(
            destination=SB_SERVICE, path=path, interface=interface,
            member=member, signature=signature, body=body or [],
        ))
        if reply is None or reply.message_type != MessageType.METHOD_RETURN:
            raise RuntimeError(f"{interface}.{member} failed: {reply.body if reply else 'no reply'}")
        return reply.body

    async def _sb_prop(self, path: str, interface: str, prop: str) -> object:
        body = await self._sb_call(path, "org.freedesktop.DBus.Properties", "Get", "ss", [interface, prop])
        return body[0].value

    async def set_brightness(self, percent: int) -> None:
        """Set KDE's normal brightness on every display via PowerDevil (no OSD)."""
        pct = max(0, min(100, int(percent)))
        names = await self._sb_prop(SB_PATH, SB_IFACE, "DisplaysDBusNames")
        for name in names or []:
            path = f"{SB_PATH}/{name}"
            top = int(await self._sb_prop(path, SB_DISPLAY_IFACE, "MaxBrightness"))
            await self._sb_call(path, SB_DISPLAY_IFACE, "SetBrightness", "iu",
                                [round(pct * top / 100), SB_SUPPRESS_INDICATOR])
        logger.info("KDE brightness set to %d%% on %s", pct, list(names or []))
        self.normal_pct = pct
        if self.is_dimmed and not self.blacked_out:
            await self._apply_dimming()  # keep the parked level absolute

    async def restore(self) -> None:
        self.blacked_out = False
        if not self.is_dimmed:
            return
        outputs = await self.get_enabled_outputs()
        args = ["kscreen-doctor", *[f"output.{name}.dimming.100" for name in outputs]]
        logger.info("Restoring display dimming to 100%%: %s", outputs)
        try:
            proc = await asyncio.create_subprocess_exec(*args)
            await proc.wait()
            self.is_dimmed = False
        except Exception as e:
            logger.error("Failed to restore display dimming: %s", e)


class PowerInhibitor:
    """Async sleep & screensaver inhibitor across PowerDevil, ScreenSaver, and systemd-logind."""

    supported = True

    def __init__(
        self,
        corner_cfg: CornerConfig,
        session_bus: MessageBus | None = None,
        system_bus: MessageBus | None = None,
    ):
        self.cfg = corner_cfg
        self.session_bus = session_bus
        self.system_bus = system_bus
        self._owns_session_bus = False
        self._owns_system_bus = False

        self.pm_cookie: int | None = None
        self.ss_cookie: int | None = None
        self.login_fd: int | None = None

    async def _ensure_buses(self) -> None:
        if self.session_bus is None and (self.cfg.inhibit_sleep or self.cfg.inhibit_screensaver):
            self.session_bus = await MessageBus(bus_type=BusType.SESSION).connect()
            self._owns_session_bus = True
        if self.system_bus is None and self.cfg.inhibit_systemd:
            self.system_bus = await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=True).connect()
            self._owns_system_bus = True

    async def inhibit(self, app_name: str = "Lumitron-Corner", reason: str = "Mouse pointer parked in corner") -> None:
        await self._ensure_buses()

        # 1. KDE PowerDevil
        if self.cfg.inhibit_sleep and self.session_bus and self.pm_cookie is None:
            try:
                reply = await self.session_bus.call(
                    Message(
                        destination="org.kde.Solid.PowerManagement",
                        path="/org/freedesktop/PowerManagement/Inhibit",
                        interface="org.freedesktop.PowerManagement.Inhibit",
                        member="Inhibit",
                        signature="ss",
                        body=[app_name, reason],
                    )
                )
                if reply and reply.message_type == MessageType.METHOD_RETURN and reply.body:
                    self.pm_cookie = int(reply.body[0])
                    logger.debug("PowerManagement inhibited (cookie=%d)", self.pm_cookie)
            except Exception as e:
                logger.warning("PowerManagement.Inhibit failed: %s", e)

        # 2. ScreenSaver / KScreenLocker
        if self.cfg.inhibit_screensaver and self.session_bus and self.ss_cookie is None:
            try:
                reply = await self.session_bus.call(
                    Message(
                        destination="org.freedesktop.ScreenSaver",
                        path="/ScreenSaver",
                        interface="org.freedesktop.ScreenSaver",
                        member="Inhibit",
                        signature="ss",
                        body=[app_name, reason],
                    )
                )
                if reply and reply.message_type == MessageType.METHOD_RETURN and reply.body:
                    self.ss_cookie = int(reply.body[0])
                    logger.debug("ScreenSaver inhibited (cookie=%d)", self.ss_cookie)
            except Exception as e:
                logger.warning("ScreenSaver.Inhibit failed: %s", e)

        # 3. systemd-logind block lock
        if self.cfg.inhibit_systemd and self.system_bus and self.login_fd is None:
            try:
                reply = await self.system_bus.call(
                    Message(
                        destination="org.freedesktop.login1",
                        path="/org/freedesktop/login1",
                        interface="org.freedesktop.login1.Manager",
                        member="Inhibit",
                        signature="ssss",
                        body=["sleep:idle", app_name, reason, "block"],
                    )
                )
                if reply and reply.message_type == MessageType.METHOD_RETURN and reply.unix_fds:
                    self.login_fd = int(reply.unix_fds[0])
                    logger.debug("systemd-logind inhibited (fd=%d)", self.login_fd)
            except Exception as e:
                logger.warning("login1.Inhibit failed: %s", e)

        logger.info("System sleep & screensaver inhibition active")

    async def uninhibit(self) -> None:
        if self.session_bus and self.pm_cookie is not None:
            try:
                await self.session_bus.call(
                    Message(
                        destination="org.kde.Solid.PowerManagement",
                        path="/org/freedesktop/PowerManagement/Inhibit",
                        interface="org.freedesktop.PowerManagement.Inhibit",
                        member="UnInhibit",
                        signature="u",
                        body=[self.pm_cookie],
                    )
                )
                logger.debug("PowerManagement un-inhibited (cookie=%d)", self.pm_cookie)
            except Exception as e:
                logger.warning("PowerManagement.UnInhibit failed: %s", e)
            self.pm_cookie = None

        if self.session_bus and self.ss_cookie is not None:
            try:
                await self.session_bus.call(
                    Message(
                        destination="org.freedesktop.ScreenSaver",
                        path="/ScreenSaver",
                        interface="org.freedesktop.ScreenSaver",
                        member="UnInhibit",
                        signature="u",
                        body=[self.ss_cookie],
                    )
                )
                logger.debug("ScreenSaver un-inhibited (cookie=%d)", self.ss_cookie)
            except Exception as e:
                logger.warning("ScreenSaver.UnInhibit failed: %s", e)
            self.ss_cookie = None

        if self.login_fd is not None:
            try:
                os.close(self.login_fd)
                logger.debug("systemd-logind inhibit FD closed")
            except OSError as e:
                logger.warning("Failed closing login1 FD: %s", e)
            self.login_fd = None

        logger.info("System sleep & screensaver inhibition released")

    async def close(self) -> None:
        await self.uninhibit()
        if self._owns_session_bus and self.session_bus:
            self.session_bus.disconnect()
            self.session_bus = None
        if self._owns_system_bus and self.system_bus:
            self.system_bus.disconnect()
            self.system_bus = None


def install_kwin_corner_script(cfg: CornerConfig, disable_legacy: bool = True) -> None:
    """Install/update the native KWin declarative script for corner parking ([corner] position)."""
    KWIN_SCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    (KWIN_SCRIPT_DIR / "contents" / "ui").mkdir(parents=True, exist_ok=True)

    metadata = {
        "KPackageStructure": "KWin/Script",
        "KPlugin": {
            "Id": KWIN_SCRIPT_ID,
            "Name": "LG C6 Corner Dim & Keep-Awake",
            "Description": "Notifies the lumitron daemon when the cursor is parked in the configured screen corner",
            "Authors": [{"Name": "Tim J Edwards"}],
        },
        "X-Plasma-API": "declarativescript",
    }
    (KWIN_SCRIPT_DIR / "metadata.json").write_text(json.dumps(metadata, indent=4) + "\n", encoding="utf-8")

    qml = f"""import QtQuick
import org.kde.kwin

Item {{
    id: root

    property int cornerWidth: {cfg.corner_width_px}
    property int cornerHeight: {cfg.corner_height_px}
    property bool cornerTop: {"true" if cfg.position.startswith("top") else "false"}
    property bool cornerRight: {"true" if cfg.position.endswith("right") else "false"}
    property int parkDelay: {cfg.park_delay_ms}
    property int httpPort: {cfg.http_port}
    property bool isParked: false

    Component.onCompleted: {{
        console.info("LG_C6_CORNER: KWin corner script ready (w=" + root.cornerWidth + ", h=" + root.cornerHeight + ", delay=" + root.parkDelay + "ms, port=" + root.httpPort + ")");
    }}

    Timer {{
        id: parkTimer
        interval: root.parkDelay
        repeat: false
        onTriggered: {{
            if (!root.isParked) {{
                root.isParked = true;
                root.notify("park");
            }}
        }}
    }}

    function notify(action) {{
        try {{
            var xhr = new XMLHttpRequest();
            xhr.open("GET", "http://127.0.0.1:" + root.httpPort + "/" + action);
            xhr.setRequestHeader("X-Lumitron", "kwin-corner");
            xhr.send();
        }} catch (e) {{
            console.warn("LG_C6_CORNER_ERROR: " + e);
        }}
    }}

    function inRect(cp, x, y, w, h) {{
        var inX = root.cornerRight ? cp.x >= x + w - root.cornerWidth : cp.x <= x + root.cornerWidth;
        var inY = root.cornerTop ? cp.y <= y + root.cornerHeight : cp.y >= y + h - root.cornerHeight;
        return inX && inY;
    }}

    function checkCursor() {{
        var cp = Workspace.cursorPos;
        var inCorner = false;
        var outs = Workspace.screens;

        if (outs && outs.length > 0) {{
            for (var i = 0; i < outs.length; ++i) {{
                var g = outs[i].geometry;
                if (root.inRect(cp, g.x, g.y, g.width, g.height)) {{
                    inCorner = true;
                    break;
                }}
            }}
        }} else {{
            if (root.inRect(cp, 0, 0, Workspace.workspaceWidth, Workspace.workspaceHeight)) {{
                inCorner = true;
            }}
        }}

        if (inCorner) {{
            if (!root.isParked && !parkTimer.running) {{
                parkTimer.start();
            }}
        }} else {{
            if (parkTimer.running) {{
                parkTimer.stop();
            }}
            if (root.isParked) {{
                root.isParked = false;
                root.notify("unpark");
            }}
        }}
    }}

    Connections {{
        target: Workspace
        function onCursorPosChanged() {{
            root.checkCursor();
        }}
    }}
}}
"""
    (KWIN_SCRIPT_DIR / "contents" / "ui" / "main.qml").write_text(qml, encoding="utf-8")

    try:
        if disable_legacy:
            subprocess.run(
                ["kwriteconfig6", "--file", "kwinrc", "--group", "Plugins", "--key", "corner-dim-inhibitEnabled", "false"],
                check=False,
            )
        _set_kwin_corner_script(True)
        logger.info("KWin script '%s' installed and reloaded (%s corner)", KWIN_SCRIPT_ID, cfg.position)
    except Exception as e:
        logger.warning("Failed enabling KWin script: %s", e)


def _set_kwin_corner_script(enabled: bool) -> None:
    """Enable or disable the corner script in kwinrc and make KWin act on it now. A loaded script keeps running
    the QML it was loaded with, so it is unloaded first; reconfigure and Scripting.start then load it again
    (the new corner) if enabled."""
    subprocess.run(
        ["kwriteconfig6", "--file", "kwinrc", "--group", "Plugins", "--key", f"{KWIN_SCRIPT_ID}Enabled",
         "true" if enabled else "false"],
        check=True,
    )
    subprocess.run(["qdbus6", "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting.unloadScript", KWIN_SCRIPT_ID],
                   check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["qdbus6", "org.kde.KWin", "/KWin", "org.kde.KWin.reconfigure"], check=False)
    if enabled:  # what the KWin Scripts settings page does after a save: load enabled scripts not loaded yet
        subprocess.run(["qdbus6", "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting.start"],
                       check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def uninstall_kwin_corner_script() -> None:
    """Corner "None": disable and unload the corner script (its files stay for the next install)."""
    try:
        _set_kwin_corner_script(False)
        logger.info("KWin script '%s' disabled", KWIN_SCRIPT_ID)
    except Exception as e:
        logger.warning("Failed disabling KWin script: %s", e)
