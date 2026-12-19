"""Generic update-notice layer for the Lumitron PC companion.

Polls registered ``UpdateSource`` objects (starting with ``PanelUpdateSource`` for the ESP32 panel),
maps machine-readable gate/failure reasons to human text, and sends a desktop notification once per
``(source, version)`` with an "Update now" action.

``HostUpdateSource`` adapts ``host_update.py`` (the PC app's own signed feed) to the same interface; it checks
the network at most once per ``host_update.CHECK_INTERVAL_S`` and hides itself when no release key is pinned.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import shlex
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from . import oslayer
from .lumitron_client import LumitronError, LumitronSuspended
from .oslayer.base import Notifier

logger = logging.getLogger("lumitron_host.updates")

NOTIFIED_PATH = oslayer.current().paths.state_dir / "updates_notified.json"
ACTION_UPDATE_NOW = "update_now"
ACTION_UPDATE_AT_START = "update_at_start"  # PC app installer only: download now, install at the next app start
_BUSY_STATES = ("checking", "downloading", "installing")

_REASON_TEXT: dict[str, str] = {
    "rail usb": "The panel's main power (its Molex cable) isn't connected, so it can't update",
    "no time": "Panel clock not set yet",
    "outside window": "Outside automatic update window",
    "user present": "Waiting until you're away",
    "bad version": "Version previously failed on this panel",
    "bad signature": "Update signature could not be verified",
    "no wifi": "Panel has no Wi-Fi connection",
    "no space": "Not enough free flash space on the panel",
    "no slot": "Panel is not set up for over-the-air updates",
    "no key": "Panel has no update signing key",
    "insecure feed": "Update feed URL must use HTTPS",
    "bad feed": "Update feed could not be parsed",
    "bad manifest": "Update manifest is invalid",
    "schema": "Update manifest format is not supported",
    "product": "Update is not for this panel",
    "channel": "Update channel mismatch",
    "abi": "Update requires a newer MicroPython image (USB update needed)",
    "boot layer too old": "Update requires a newer boot layer (USB update needed)",
    "on trial": "Panel is still verifying the previous update",
    "busy": "Update is already in progress",
    "offline": "Panel is offline",
    "suspended": "System is suspending",
    "updates unavailable": "Panel does not support over-the-air updates",
    "unknown cmd": "Panel firmware does not support remote updates",
}


def human_reason(reason: str | None) -> str:
    """Turn a panel machine-readable gate or failure reason into user-facing text."""
    if not reason:
        return ""
    raw = str(reason).strip()
    if not raw:
        return ""
    if raw in _REASON_TEXT:
        return _REASON_TEXT[raw]
    if raw.startswith("updates disabled:"):
        detail = raw.split(":", 1)[1].strip()
        return human_reason(detail) if detail else "Updates are disabled on this panel"
    if raw.startswith("http "):
        return f"Update server error ({raw})"
    if raw.startswith("net:"):
        return "Could not reach the update server"
    if raw.startswith("timeout "):
        return "Update download timed out"
    if raw.startswith("hash "):
        return "Downloaded update file failed verification"
    if raw.startswith("short read "):
        return "Update download was interrupted"
    if raw.startswith("copy mismatch "):
        return "Local slot file verification failed"
    if raw.startswith("too long "):
        return "Downloaded update file exceeded expected size"
    return raw


@dataclass(frozen=True)
class UpdateInfo:
    source: str
    current: str
    version: str
    notes: str | None = None
    url: str | None = None
    can_apply: bool = True
    can_schedule: bool = False


@dataclass(frozen=True)
class ApplyResult:
    ok: bool
    state: str = ""
    reason: str | None = None
    message: str = ""
    update: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": self.ok,
            "state": self.state,
            "reason": self.reason,
            "message": self.message,
        }
        if self.update is not None:
            out["update"] = self.update
        return out


@runtime_checkable
class UpdateSource(Protocol):
    """Source of available updates (e.g. the ESP32 panel, or a future ``host_update.py``)."""

    name: str

    def check(self, channel: str = "stable") -> UpdateInfo | None | Awaitable[UpdateInfo | None]: ...

    def apply(self) -> ApplyResult | Awaitable[ApplyResult]: ...


def panel_update_view(panel: dict[str, Any] | None) -> dict[str, Any]:
    """Normalized panel update status for ``GET /lumitron/state`` and the Manager banner."""
    p = panel if isinstance(panel, dict) else {}
    upd = p.get("update")
    current = str(p.get("version") or "dev")
    ch = p.get("channel")
    channel = ch if ch in ("stable", "beta") else None  # the panel's update channel (device.json), None: unknown
    if not isinstance(upd, dict):
        return {
            "state": "unknown",
            "available": None,
            "current": current,
            "channel": channel,
            "reason": None,
            "reason_text": "",
            "progress": None,
            "trial": False,
            "auto": None,
            "hold": False,
            "event": None,
        }
    reason = upd.get("reason")
    return {
        "state": str(upd.get("state") or "idle"),
        "available": upd.get("available"),
        "current": current,
        "channel": channel,
        "reason": reason,
        "reason_text": human_reason(reason),
        "progress": upd.get("progress"),
        "trial": bool(upd.get("trial")),
        "auto": upd.get("auto"),
        "hold": bool(upd.get("hold")),
        "event": upd.get("event"),
    }


class PanelUpdateSource:
    """Reads the panel's reported ``update`` state and triggers installs over TCP 5008 (UDP fallback)."""

    name = "panel"

    def __init__(self, controller: Any):
        self.controller = controller

    def check(self, channel: str = "stable") -> UpdateInfo | None:
        panel = getattr(self.controller, "panel", None)
        if not isinstance(panel, dict):
            return None
        upd = panel.get("update")
        if not isinstance(upd, dict) or upd.get("state") != "available":
            return None
        version = upd.get("available")
        if not isinstance(version, str) or not version:
            return None
        current = str(panel.get("version") or "dev")
        can_apply = not bool(upd.get("trial"))
        return UpdateInfo(
            source=self.name,
            current=current,
            version=version,
            notes=None,
            url=None,
            can_apply=can_apply,
        )

    def status(self) -> dict[str, Any] | None:
        panel = getattr(self.controller, "panel", None)
        if not isinstance(panel, dict) or not panel:
            return None
        upd = panel.get("update")
        return upd if isinstance(upd, dict) else None

    async def _command(self, action: str, **extra: Any) -> ApplyResult:
        ctl = self.controller
        host = getattr(ctl, "host", None)
        if not host:
            return ApplyResult(ok=False, state="offline", reason="offline", message=human_reason("offline"))
        reply: dict[str, Any]
        try:
            reply = await ctl._tcp_call(lambda: ctl.client.update(host, action, **extra))
            if not reply.get("ok") and "unknown cmd" in str(reply.get("error") or ""):
                # Older proto-1 firmware only exposed `update` on UDP 5007
                if getattr(ctl, "suspended", False):
                    raise LumitronSuspended("system is suspending")
                reply = await ctl.client.request(host, "update", action=action, **extra)
        except LumitronSuspended:
            return ApplyResult(ok=False, state="suspended", reason="suspended", message=human_reason("suspended"))
        except (LumitronError, OSError, asyncio.TimeoutError, ValueError) as e:
            return ApplyResult(ok=False, state="failed", reason=str(e), message=human_reason(str(e)))
        if not reply.get("ok"):
            err = str(reply.get("error") or "update refused")
            return ApplyResult(ok=False, state="failed", reason=err, message=human_reason(err))
        upd = reply.get("update")
        if isinstance(upd, dict) and isinstance(getattr(ctl, "panel", None), dict) and ctl.panel:
            ctl.panel["update"] = upd
            if hasattr(ctl, "kick"):
                ctl.kick()
        state = str(upd.get("state") or "") if isinstance(upd, dict) else ""
        reason = upd.get("reason") if isinstance(upd, dict) else None
        msg = human_reason(reason)
        blocked = state in ("available", "failed") and bool(reason)
        return ApplyResult(
            ok=not blocked,
            state=state,
            reason=reason,
            message=msg,
            update=upd if isinstance(upd, dict) else None,
        )

    async def apply(self, usb_ok: bool = False) -> ApplyResult:
        """Manual install. ``usb_ok``: the user chose to update without the main (Molex) power (OTA.md 6.2)."""
        return await self._command("install", **({"usb_ok": True} if usb_ok else {}))

    async def check_now(self) -> ApplyResult:
        return await self._command("check")

    async def set_channel(self, channel: str) -> ApplyResult:
        """The panel's update channel (`stable` / `beta`), saved in its device.json (OTA.md `update settings`)."""
        res = await self._command("settings", channel=channel)
        panel = getattr(self.controller, "panel", None)
        if res.ok and isinstance(panel, dict) and panel:
            panel["channel"] = channel  # shown at once; the next `state` poll confirms it
        return res

    async def dismiss(self) -> ApplyResult:
        return await self._command("dismiss")


def _load_notified(path: Path) -> set[tuple[str, str]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    items = raw.get("notified") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return set()
    out: set[tuple[str, str]] = set()
    for pair in items:
        if isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) and x for x in pair):
            out.add((pair[0], pair[1]))
    return out


def _save_notified(notified: set[tuple[str, str]], path: Path) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        data = {"notified": [[s, v] for s, v in sorted(notified)]}
        tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        logger.debug("Could not save %s: %s", path, e)


async def _maybe_await(val: Any) -> Any:
    return await val if inspect.isawaitable(val) else val


class HostUpdateSource:
    """The PC app itself (``host_update.py``): daily, off the event loop, with its own channel.

    The ``channel`` passed to ``check`` by ``UpdateNotifier`` is the panel's; the host uses ``get_channel``.
    ``UpdateDisabled`` (no pinned release key, or a source checkout with no version) turns the source off
    for the rest of the run. Network failures retry after ``retry_s``.
    """

    name = "host"

    def __init__(
        self,
        get_channel: Callable[[], str] = lambda: "stable",
        on_restart: Callable[[], None] | None = None,
        *,
        interval_s: float | None = None,
        retry_s: float = 3600.0,
        check_fn: Callable[..., Any] | None = None,
        apply_fn: Callable[..., Any] | None = None,
        schedule_fn: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        current_fn: Callable[[], str | None] | None = None,
    ):
        from . import host_update

        self._hu = host_update
        self.get_channel = get_channel
        self._current_fn = current_fn or host_update.current_version
        self.on_restart = on_restart
        self.interval_s = host_update.CHECK_INTERVAL_S if interval_s is None else interval_s
        self.retry_s = retry_s
        self._check_fn = check_fn or host_update.check
        self._apply_fn = apply_fn or host_update.apply
        self._schedule_fn = schedule_fn or host_update.schedule
        self.scheduled: str | None = None  # version downloaded and set to install at the next start (this run)
        self.installing = False             # an "Update now" / "At next start" download or launch is running
        self._restarting = False            # the installer was started: nothing else may start or schedule
        self._clock = clock
        self.disabled: str | None = None
        self._next_at = 0.0
        self._checked_channel: str | None = None
        self._info: Any = None  # host_update.UpdateInfo
        self.last_checked: float | None = None   # wall-clock time of the last completed check
        self.last_error: str = ""
        self.checking = False
        self._lock = asyncio.Lock()

    def channel(self) -> str:
        """The feed to check: the configured channel, except that a beta build follows ``beta``. Every stable tag
        also publishes to ``beta`` (RELEASING.md), so a beta install gets both newer betas and the next stable
        release; once it runs a stable version it is back on the configured channel."""
        ch = self.get_channel() or "stable"
        if ch == "stable":
            try:
                cur = self._current_fn() or ""
            except Exception:
                cur = ""
            if "-beta." in cur:
                return "beta"
        return ch

    async def check(self, channel: str = "stable") -> UpdateInfo | None:
        if self.disabled:
            return None
        ch = self.channel()
        if ch == self._checked_channel and self._clock() < self._next_at:
            return self._view()
        async with self._lock:
            if self.disabled:
                return None
            ch = self.channel()
            if ch == self._checked_channel and self._clock() < self._next_at:
                return self._view()
            self.checking = True
            try:
                info = await asyncio.to_thread(self._check_fn, ch)
            except self._hu.UpdateDisabled as e:
                self.disabled = str(e) or "disabled"
                logger.info("PC app update checks off: %s", self.disabled)
                self._info = None
                return None
            except Exception as e:
                logger.debug("PC app update check failed: %s", e)
                self.last_error = str(e) or type(e).__name__
                self._next_at = self._clock() + self.retry_s
                self._checked_channel = ch
                return self._view()
            finally:
                self.checking = False
            self._info = info
            self.last_error = ""
            self.last_checked = time.time()
            self._checked_channel = ch
            self._next_at = self._clock() + self.interval_s
            return self._view()

    async def check_now(self) -> dict[str, Any]:
        """Manual "Check now": skip the daily wait (UpdateNotifier still notifies on its next poll)."""
        if not self.checking:
            self._next_at = 0.0
        await self.check()
        return self.status()

    def _view(self) -> UpdateInfo | None:
        i = self._info
        if i is None:
            return None
        return UpdateInfo(source="host", current=i.current, version=i.version, notes=i.notes or None,
                          url=i.url or None, can_apply=True, can_schedule=i.kind == "installer")

    def status(self) -> dict[str, Any]:
        v = self._view()
        try:
            current = self._hu.current_version() or ""
        except Exception:
            current = ""
        out: dict[str, Any] = {
            "enabled": self.disabled is None,
            "channel": self.channel(),
            "current": current,
            "checking": self.checking,
            "last_checked": self.last_checked,
            "error": self.last_error,
            "available": None,
            "scheduled": self.scheduled,
            "installing": self.installing or self._restarting,
        }
        if self.disabled:
            out["disabled"] = self.disabled
        if v is not None:
            out.update(available=v.version, current=v.current, notes=v.notes or "",
                       kind=self._info.kind, command=self._info.command_text if self._info.kind != "installer" else "")
        return out

    def _busy(self) -> ApplyResult | None:
        if self._restarting:
            return ApplyResult(ok=False, state="restarting", reason="busy", message="The PC app update is already installing")
        if self.installing:
            return ApplyResult(ok=False, state="downloading", reason="busy", message="A PC app update is already downloading")
        return None

    async def apply(self) -> ApplyResult:
        info = self._info
        if info is None:
            return ApplyResult(ok=False, state="failed", reason="none", message="No PC app update available")
        busy = self._busy()
        if busy is not None:
            return busy
        self.installing = True  # "Update now" and "At next start" never run side by side (one download, one launch)
        try:
            res = await asyncio.to_thread(self._apply_fn, info, user_confirmed=True)
        except Exception as e:
            return ApplyResult(ok=False, state="failed", reason="error", message=f"PC app update failed: {e}")
        finally:
            self.installing = False
        if res.kind == "restarting":
            self._restarting = True
            self.scheduled = None  # host_update.apply cleared the pending marker
            # on_restart returns None once a restart is under way, or why it can't restart (e.g. a Linux daemon
            # not started by systemd): the new version is installed and runs from the next start
            why = self.on_restart() if self.on_restart is not None else None
            if why:
                self._restarting = False
                self._info = None
                return ApplyResult(ok=True, state="installed",
                                   message=f"Installed Lumitron v{info.version}; restart Lumitron to use it ({why})")
            return ApplyResult(ok=True, state="restarting", message=f"Installing Lumitron v{info.version}; it restarts by itself")
        if res.kind == "manual":
            if res.command:   # quoted: it is pasted into a shell
                msg = f"To update the PC app, run: {shlex.join(res.command)}"
                if res.message and res.message.startswith("can't update by itself"):
                    msg = f"Lumitron {res.message}: {shlex.join(res.command)}"
            elif res.message:
                msg = res.message
            else:
                msg = f"To update the PC app, run: {info.command_text}"
            return ApplyResult(ok=True, state="manual", message=msg)
        return ApplyResult(ok=True, state=res.kind, message=res.message)

    async def schedule(self) -> ApplyResult:
        """"Install at next start": download + verify now; the app installs it when it next starts."""
        info = self._info
        if info is None:
            return ApplyResult(ok=False, state="failed", reason="none", message="No PC app update available")
        if info.kind != "installer":
            return await self.apply()  # Linux: nothing to schedule, show the command instead
        busy = self._busy()
        if busy is not None:
            return busy
        self.installing = True
        try:
            res = await asyncio.to_thread(self._schedule_fn, info, user_confirmed=True)
        except Exception as e:
            return ApplyResult(ok=False, state="failed", reason="error", message=f"PC app update failed: {e}")
        finally:
            self.installing = False
        if res.kind != "scheduled":
            return ApplyResult(ok=False, state="failed", reason=res.kind,
                               message=res.message or "PC app update could not be scheduled")
        self.scheduled = info.version
        return ApplyResult(ok=True, state="scheduled",
                           message=f"Lumitron v{info.version} installs the next time the app starts")


class UpdateNotifier:
    """Polls registered ``UpdateSource``s and notifies once per ``(source, version)``."""

    def __init__(self, notifier: Notifier, state_path: Path = NOTIFIED_PATH):
        self.notifier = notifier
        self.state_path = state_path
        self._sources: dict[str, UpdateSource] = {}
        self._notified: set[tuple[str, str]] = _load_notified(state_path)
        self.available: dict[str, UpdateInfo] = {}
        self.last_apply: dict[str, ApplyResult] = {}
        self._pending_apply: set[str] = set()
        self._stop = asyncio.Event()

    def register_source(self, source: UpdateSource) -> None:
        """Register an update source by name.

        A future ``host_update.py`` (``name = "host"``, ``check(channel) -> UpdateInfo | None``,
        ``apply() -> ApplyResult``) plugs in here with no changes to this class.
        """
        self._sources[source.name] = source

    def unregister_source(self, name: str) -> None:
        """Stop polling a source (the PC app's update checks turned off in Settings)."""
        self._sources.pop(name, None)
        self.available.pop(name, None)
        self._pending_apply.discard(name)

    def get_source(self, name: str) -> UpdateSource | None:
        return self._sources.get(name)

    def has_notified(self, source: str, version: str) -> bool:
        return (source, version) in self._notified

    def _mark_notified(self, source: str, version: str) -> None:
        self._notified.add((source, version))
        _save_notified(self._notified, self.state_path)

    async def _notify_apply_failed(self, message: str) -> None:
        try:
            await self.notifier.notify("Lumitron update could not start", message)
        except Exception as e:
            logger.debug("Update failure notification failed: %s", e)

    async def _check_pending_apply(self, name: str, src: UpdateSource) -> None:
        if name not in self._pending_apply:
            return
        status_fn = getattr(src, "status", None)
        if not callable(status_fn):
            self._pending_apply.discard(name)
            return
        try:
            upd = await _maybe_await(status_fn())
        except Exception as e:
            logger.debug("Pending update status check for %s failed: %s", name, e)
            return
        if not isinstance(upd, dict):
            return
        state = str(upd.get("state") or "")
        if state in _BUSY_STATES:
            return
        self._pending_apply.discard(name)
        reason = upd.get("reason")
        if state == "failed" or (state == "available" and reason):
            msg = human_reason(reason) or ("Update failed" if state == "failed" else "")
            self.last_apply[name] = ApplyResult(
                ok=False,
                state=state,
                reason=reason,
                message=msg,
                update=dict(upd),
            )
            if msg:
                await self._notify_apply_failed(msg)

    async def _on_action(self, source_name: str, action_id: str) -> None:
        if action_id == ACTION_UPDATE_AT_START:
            res = await self.schedule(source_name)
            if res.message:
                try:
                    await self.notifier.notify("Lumitron update" if res.ok else "Lumitron update could not start",
                                               res.message)
                except Exception as e:
                    logger.debug("Update scheduled notification failed: %s", e)
            return
        if action_id != ACTION_UPDATE_NOW:
            return
        res = await self.apply(source_name)
        if not res.ok and res.message:
            self._pending_apply.discard(source_name)
            await self._notify_apply_failed(res.message)
        elif res.ok and res.state in _BUSY_STATES:
            self._pending_apply.add(source_name)
        elif res.ok and res.state in ("manual", "installed") and res.message:
            try:
                await self.notifier.notify("Lumitron update", res.message)
            except Exception as e:
                logger.debug("Update instructions notification failed: %s", e)

    async def poll_once(self, channel: str = "stable") -> list[UpdateInfo]:
        found: list[UpdateInfo] = []
        for name, src in list(self._sources.items()):
            await self._check_pending_apply(name, src)
            try:
                info = await _maybe_await(src.check(channel))
            except Exception as e:
                logger.debug("Update check for %s failed: %s", name, e)
                continue
            if info is None:
                self.available.pop(name, None)
                continue
            self.available[name] = info
            found.append(info)
            if not self.has_notified(info.source, info.version):
                label = {"host": "PC app"}.get(info.source, info.source)
                title = f"Lumitron {label} update v{info.version} available"
                if info.notes:
                    body = info.notes
                elif info.current and info.current != "dev":
                    body = f"Currently running v{info.current}."
                else:
                    body = "Ready to install."
                actions = [(ACTION_UPDATE_NOW, "Update now")] if info.can_apply else []
                if info.can_schedule:
                    actions.append((ACTION_UPDATE_AT_START, "Install at next start"))
                try:
                    delivered = await self.notifier.notify(
                        title,
                        body,
                        actions=actions,
                        on_action=(lambda aid, s=info.source: self._on_action(s, aid)) if actions else None,
                    )
                except Exception as e:
                    logger.debug("Update notification failed for %s %s: %s", info.source, info.version, e)
                    continue
                if delivered:
                    self._mark_notified(info.source, info.version)
        return found

    async def apply(self, source_name: str = "panel", **kwargs: Any) -> ApplyResult:
        src = self._sources.get(source_name)
        if src is None:
            res = ApplyResult(ok=False, state="failed", reason="unknown source",
                              message=f"Unknown update source {source_name!r}")
            self.last_apply[source_name] = res
            return res
        res = await _maybe_await(src.apply(**kwargs))
        if not isinstance(res, ApplyResult):
            if isinstance(res, dict):
                res = ApplyResult(
                    ok=bool(res.get("ok", True)),
                    state=str(res.get("state") or ""),
                    reason=res.get("reason"),
                    message=str(res.get("message") or human_reason(res.get("reason"))),
                    update=res.get("update") if isinstance(res.get("update"), dict) else None,
                )
            else:
                res = ApplyResult(ok=bool(res))
        self.last_apply[source_name] = res
        return res

    async def schedule(self, source_name: str = "host") -> ApplyResult:
        """"Install at next start" for a source that supports it (the PC app's installer)."""
        src = self._sources.get(source_name)
        fn = getattr(src, "schedule", None)
        if not callable(fn):
            res = ApplyResult(ok=False, state="failed", reason="unsupported",
                              message=f"{source_name!r} updates can't be scheduled")
        else:
            res = await _maybe_await(fn())
        self.last_apply[source_name] = res
        return res

    def stop(self) -> None:
        self._stop.set()

    async def run(
        self,
        interval_s: float = 15.0,
        get_channel: Callable[[], str] | None = None,
    ) -> None:
        self._stop.clear()
        while not self._stop.is_set():
            channel = get_channel() if get_channel is not None else "stable"
            await self.poll_once(channel)
            wait_s = min(interval_s, 2.0) if self._pending_apply else interval_s
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=wait_s)
            except asyncio.TimeoutError:
                pass
