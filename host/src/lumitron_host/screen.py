"""Lumitron screen mirror: selector overlay + capture worker orchestration.

States:
  off        nothing captured; panels keep showing their last image
  selecting  fullscreen QML overlay is up; the panel previews the box live
  streaming  overlay gone; the locked rectangle keeps streaming (deltas only)

The heavy lifting (capture, resampling, UDP) happens in a worker process speaking JSON lines:
``screen_worker.py`` under the system python3 on Linux (portal/PipeWire; PyGObject + numpy), and
``oslayer/windows/screen_worker.py`` on Windows (GDI grabs; the app's own interpreter, or
``Lumitron.exe --screen-worker`` when frozen).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import ui
from .config import CONFIG_DIR, CornerConfig, ScreenConfig

logger = logging.getLogger("lumitron_host.screen")

_HERE = Path(__file__).resolve().parent
WORKER_PATH = _HERE / "screen_worker.py"
TOKEN_PATH = CONFIG_DIR / "screen_restore_token"

SAMPLERS = ("linear", "detail", "sharp", "pixel", "outline")
CONTRAST_STEPS = 8
DEFAULT_DIMS = (21, 31)
CAPTURE_START_TIMEOUT_S = 120.0   # includes time spent in KDE's screen-share dialog
DUMP_PATH = Path.home() / ".cache" / "lumitron" / "screen_dump.ppm"
DIM_EFFECT = "diminactive"
DIM_MARKER = CONFIG_DIR / "screen_dim_suspended"   # present while we hold Dim Inactive unloaded

# KWin script that hides the selector overlay from every screencast (KWin >= 6.x
# Window.excludeFromCapture), so the box frame/toast can never end up on the panel,
# however far the captured frames lag behind the overlay while panning or zooming.
# Match only the selector (screen_overlay.qml): a layer-shell surface of the qml runtime
# (class "qml": layer-shell has no app_id) that covers the whole output. KWin shows no
# title for layer-shell surfaces (caption ""; "lumitron-screen-selector" is accepted in case
# a later KWin passes it through), and it is never an xdg fullscreen window. The corner HUD
# is also a caption-less "qml" surface but never covers the output; the Lumitron Manager is an
# xdg toplevel (class "org.qt-project.qml", caption "Lumitron"), so maximising or
# fullscreening it never hides it from the mirror.
KWIN_EXCLUDE_ID = "lumitron-capture-exclude-v2"
KWIN_EXCLUDE_LEGACY_IDS = ("lg-c6-capture-exclude", "lg-c6-capture-exclude-v2")  # pre-rename ids
KWIN_EXCLUDE_QML = """import QtQuick
import org.kde.kwin

Item {
    function isOverlay(w) {
        if (!w || w.resourceClass !== "qml" || !w.output || w.fullScreen) return false;
        if (w.caption !== "" && w.caption !== "lumitron-screen-selector") return false;
        var g = w.frameGeometry, o = w.output.geometry;
        return g.width >= o.width - 1 && g.height >= o.height - 1;
    }
    function apply(w) {
        if (isOverlay(w) && !w.excludeFromCapture) {
            w.excludeFromCapture = true;
            console.info("LG_C6_SCREEN: overlay excluded from capture");
        }
    }
    Connections {
        target: Workspace
        function onWindowAdded(w) {
            if (w && w.resourceClass === "qml") {
                apply(w);
                w.frameGeometryChanged.connect(function() { apply(w); });
            }
        }
    }
}
"""


class ScreenMirror:
    def __init__(
        self,
        cfg: ScreenConfig,
        on_select_start: Callable[[], Awaitable[None]] | None = None,
        notify: Callable[[str, str], Awaitable[None]] | None = None,
        http_port: int = CornerConfig.http_port,
    ):
        self.cfg = cfg
        self.on_select_start = on_select_start
        self.notify = notify
        self.http_port = int(http_port)

        self.state = "off"
        self.paused = False
        self.error = ""
        self.sampler = cfg.sampler if cfg.sampler in SAMPLERS else "linear"
        self.contrast = max(-CONTRAST_STEPS, min(CONTRAST_STEPS, int(cfg.contrast)))
        self.rect: dict[str, float] | None = None          # live rect (physical px)
        self.committed_rect: dict[str, float] | None = None
        self.scale_k: float = 0.0                           # overlay remembers its own; 0 = let it pick
        self._reselect_from_stream = False
        self._start_from_last = False
        self._save_cfg = False
        self._dim_suspended = False
        self._pre_select: tuple[str, int] | None = None   # (sampler, contrast) to restore on Esc

        self._worker: asyncio.subprocess.Process | None = None
        self._worker_reader: asyncio.Task[None] | None = None
        self._overlay: asyncio.subprocess.Process | None = None
        self._overlay_watch: asyncio.Task[None] | None = None
        self._capture_waiter: asyncio.Future[dict[str, Any]] | None = None
        self._still_waiter: asyncio.Future[dict[str, Any]] | None = None
        self._req_seq = 0
        self._pending_grabs: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._pending_shows: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._busy = asyncio.Lock()

        self.capture_state = "stopped"
        self.stream_info: dict[str, Any] = {}
        self.frame_size: list[int] = [0, 0]
        self.peers: list[dict[str, Any]] = []
        self.stats: dict[str, Any] = {}
        self.grid: dict[str, Any] | None = None     # detected pixel-art grid (stream px), Pixel art mode
        self._dims = DEFAULT_DIMS
        # Panels to stream to: None = LAN discovery, else these IPs (the daemon: the paired panel)
        self.scope: Callable[[], set[str] | None] | None = None
        self._scope_sent: object = None

    # ------------------------------------------------------------------ worker
    @staticmethod
    def _worker_argv(python: str) -> list[str]:
        if sys.platform == "win32":
            if getattr(sys, "frozen", False):   # PyInstaller app: no `-m`; Lumitron.exe dispatches it
                return [sys.executable, "--screen-worker"]
            return [sys.executable, "-m", "lumitron_host.oslayer.windows.screen_worker"]
        return [python, str(WORKER_PATH)]

    async def _ensure_worker(self) -> None:
        if self._worker is not None and self._worker.returncode is None:
            return
        self._scope_sent = None   # a new worker starts with LAN discovery
        args = [
            *self._worker_argv(self.cfg.python),
            "--port", str(self.cfg.udp_port),
            "--target", self.cfg.target_host,
            "--fps", str(self.cfg.fps),
            "--token", str(TOKEN_PATH),
        ]
        if not self.cfg.send_localhost:
            args.append("--no-localhost")
        env = dict(os.environ)
        if sys.platform != "win32":  # the system python3 must not pick up our venv (Windows runs our own)
            env.pop("PYTHONHOME", None)
            env.pop("PYTHONPATH", None)
            env.pop("VIRTUAL_ENV", None)
        self._worker = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            **ui.spawn_kwargs(),
        )
        self._worker_reader = asyncio.create_task(self._read_worker(self._worker))
        asyncio.create_task(self._drain_stderr(self._worker))
        logger.info("Screen worker started (pid=%s)", self._worker.pid)

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        async for line in proc.stderr:
            text = line.decode("utf-8", errors="ignore").rstrip()
            if text and "radv is not a conformant" not in text:
                logger.warning("screen worker: %s", text)

    async def _read_worker(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        async for line in proc.stdout:
            try:
                ev = json.loads(line)
            except Exception:
                continue
            kind = ev.get("ev")
            if kind == "capture":
                st = ev.get("state")
                if st == "frame":
                    self.frame_size = [int(ev.get("width", 0)), int(ev.get("height", 0))]
                    continue
                if st == "mismatch":
                    asyncio.create_task(self._on_region_share(ev))
                    continue
                if st == "started":
                    self.stream_info = {k: ev.get(k) for k in ("size", "position", "source_type")}
                    logger.info("Screen capture started: %s", self.stream_info)
                self.capture_state = st
                if st == "failed":
                    self.error = str(ev.get("error", "capture failed"))
                    logger.warning("Screen capture failed: %s", self.error)
                if self._capture_waiter is not None and not self._capture_waiter.done() and st in ("started", "failed"):
                    self._capture_waiter.set_result(ev)
                if st == "failed" and self.state != "off":
                    asyncio.create_task(self._abort("capture failed"))
            elif kind == "peers":
                self.peers = ev.get("peers", [])
                self._update_dims()
                await self._push_scope()
            elif kind == "stats":
                self.stats = {k: v for k, v in ev.items() if k != "ev"}
            elif kind == "grid":
                self.grid = {k: v for k, v in ev.items() if k != "ev"} if ev.get("pitch") else None
            elif kind == "still_sent":
                if self._still_waiter is not None and not self._still_waiter.done():
                    self._still_waiter.set_result(ev)
            elif kind == "still_done":
                if self.state == "off":
                    await self._send({"cmd": "capture_stop"})
            elif kind == "grab":
                fut = self._pending_grabs.pop(ev.get("id"), None)
                if fut is not None and not fut.done():
                    fut.set_result(ev)
            elif kind == "shown":
                fut = self._pending_shows.pop(ev.get("id"), None)
                if fut is not None and not fut.done():
                    fut.set_result(ev)
            elif kind == "log":
                logger.info("screen worker: %s", ev.get("msg"))
        logger.info("Screen worker exited (rc=%s)", proc.returncode)
        self.capture_state = "stopped"
        if self._capture_waiter is not None and not self._capture_waiter.done():
            self._capture_waiter.set_result({"state": "failed", "error": "worker exited"})
        for pending in (self._pending_grabs, self._pending_shows):
            for fut in pending.values():
                if not fut.done():
                    fut.set_result({"ok": False, "error": "worker exited"})
            pending.clear()

    async def _send(self, msg: dict[str, Any]) -> None:
        proc = self._worker
        if proc is None or proc.returncode is not None or proc.stdin is None:
            return
        try:
            proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass

    async def _push_scope(self) -> None:
        """Tell the worker which panels it may stream to, when that changed (the paired panel's IP can)."""
        hosts = None
        if self.scope is not None:
            try:
                got = self.scope()
            except Exception as e:  # noqa: BLE001 - no panel rather than every panel
                logger.debug("screen scope failed: %s", e)
                got = set()
            hosts = None if got is None else sorted(got)
        if hosts == self._scope_sent:
            return
        self._scope_sent = hosts
        await self._send({"cmd": "scope", "hosts": hosts})

    def _update_dims(self) -> None:
        alive = [p for p in self.peers if p.get("alive")]
        remote = [p for p in alive if p.get("ip") != "127.0.0.1"] or alive
        if remote:
            best = max(remote, key=lambda p: int(p["cols"]) * int(p["rows"]))
            self._dims = (int(best["cols"]), int(best["rows"]))

    # ------------------------------------------------------------------ overlay
    @staticmethod
    async def _kwin(path: str, *args: str) -> str:
        proc = await asyncio.create_subprocess_exec(
            "qdbus6", "org.kde.KWin", path, *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=3.0)
        return out.decode("utf-8", errors="ignore").strip()

    # ------------------------------------------------------------------ Dim Inactive
    async def _suspend_dim(self) -> None:
        """Unload KWin's Dim Inactive effect so the preview shows true brightness while selecting."""
        if not self.cfg.undim_while_selecting or self._dim_suspended or not sys.platform.startswith("linux"):
            return
        try:
            if await self._kwin("/Effects", "org.kde.kwin.Effects.isEffectLoaded", DIM_EFFECT) != "true":
                return
            DIM_MARKER.parent.mkdir(parents=True, exist_ok=True)
            DIM_MARKER.write_text("1\n", encoding="utf-8")
            await self._kwin("/Effects", "org.kde.kwin.Effects.unloadEffect", DIM_EFFECT)
            self._dim_suspended = True
            logger.info("Dim Inactive suspended while selecting")
        except Exception as e:
            logger.warning("Could not suspend Dim Inactive: %s", e)

    async def restore_dim(self, force: bool = False) -> None:
        """Reload Dim Inactive if we unloaded it (force: also after a crash, via the marker file)."""
        if not (self._dim_suspended or (force and DIM_MARKER.exists())):
            return
        try:
            await self._kwin("/Effects", "org.kde.kwin.Effects.loadEffect", DIM_EFFECT)
            logger.info("Dim Inactive restored")
        except Exception as e:
            logger.warning("Could not restore Dim Inactive: %s", e)
        self._dim_suspended = False
        try:
            DIM_MARKER.unlink()
        except OSError:
            pass

    # ------------------------------------------------------------------ KWin capture exclusion
    async def _ensure_capture_exclusion(self) -> None:
        """Load the KWin exclusion script once per KWin session (versioned path dodges KWin's QML cache).
        Windows: the overlay excludes itself (``SetWindowDisplayAffinity`` in ``ui/pyside_host.py``)."""
        if not sys.platform.startswith("linux"):
            return

        async def _qdbus(*args: str) -> str:
            return await self._kwin("/Scripting", *args)

        try:
            if await _qdbus("org.kde.kwin.Scripting.isScriptLoaded", KWIN_EXCLUDE_ID) == "true":
                return
            for old in KWIN_EXCLUDE_LEGACY_IDS:   # the broader v1 matcher, if this KWin session has it
                await _qdbus("org.kde.kwin.Scripting.unloadScript", old)
            digest = hashlib.sha1(KWIN_EXCLUDE_QML.encode("utf-8")).hexdigest()[:10]
            path = CONFIG_DIR / "kwin" / f"capture-exclude-{digest}.qml"
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_text(KWIN_EXCLUDE_QML, encoding="utf-8")
            await _qdbus("org.kde.kwin.Scripting.loadDeclarativeScript", str(path), KWIN_EXCLUDE_ID)
            await _qdbus("org.kde.kwin.Scripting.start")
            logger.info("Loaded KWin capture-exclusion script for the screen selector")
        except Exception as e:
            logger.warning("Could not load KWin capture-exclusion script: %s", e)

    async def _spawn_overlay(self) -> None:
        await self._ensure_capture_exclusion()
        await self._suspend_dim()
        await self._kill_overlay()
        self._overlay = await asyncio.create_subprocess_exec(
            *ui.qml_argv("overlay", ["--port", str(self.http_port)]),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            **ui.spawn_kwargs(),
        )
        proc = self._overlay
        self._overlay_watch = asyncio.create_task(self._watch_overlay(proc))

    async def _watch_overlay(self, proc: asyncio.subprocess.Process) -> None:
        err = b""
        if proc.stderr is not None:
            err = await proc.stderr.read()
        await proc.wait()
        if self._overlay is proc:
            self._overlay = None
            if self.state == "selecting":
                text = err.decode("utf-8", errors="ignore").strip()
                logger.warning("Screen overlay exited unexpectedly (rc=%s): %s", proc.returncode, text[-400:])
                await self.cancel()

    async def _kill_overlay(self) -> None:
        proc = self._overlay
        self._overlay = None
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    # ------------------------------------------------------------------ actions
    def _abort_starting(self) -> bool:
        """Abort a pending screen-share permission wait (closes KDE's dialog via the session)."""
        if self.state == "starting" and self._capture_waiter is not None and not self._capture_waiter.done():
            self._capture_waiter.set_result({"state": "failed", "error": "cancelled"})
            return True
        return False

    async def toggle(self) -> dict[str, Any]:
        if self._abort_starting():
            return self.get_state()
        if self.state == "off":
            return await self.select(from_last=False)
        if self.state == "selecting":
            return await self.cancel()
        return await self.stop()

    async def reselect(self) -> dict[str, Any]:
        if self.state == "streaming":
            return await self.select(from_last=True)
        if self.state == "off":
            return await self.select(from_last=self.committed_rect is not None)
        return self.get_state()

    async def select(self, from_last: bool = False) -> dict[str, Any]:
        async with self._busy:
            if self.state in ("selecting", "starting"):
                return self.get_state()
            if not self.cfg.enabled:
                self.error = "screen mirror disabled in config"
                return self.get_state()
            if not (sys.platform.startswith("linux") or sys.platform == "win32"):
                self.error = "the screen mirror is not supported on this OS yet"
                return self.get_state()
            self.error = ""
            self._reselect_from_stream = self.state == "streaming"
            prev_state = self.state
            await self._ensure_worker()
            await self._push_scope()

            if self.capture_state != "started":
                self.state = "starting"
                loop = asyncio.get_running_loop()
                self._capture_waiter = loop.create_future()
                await self._send({"cmd": "capture_start"})
                try:
                    res = await asyncio.wait_for(self._capture_waiter, CAPTURE_START_TIMEOUT_S)
                except asyncio.TimeoutError:
                    res = {"state": "failed", "error": "timed out waiting for screen-share permission"}
                self._capture_waiter = None
                if res.get("state") != "started":
                    err = str(res.get("error", "capture failed"))
                    self.error = "" if err == "cancelled" else err
                    await self._send({"cmd": "capture_stop"})
                    self.state = "off" if prev_state != "streaming" else prev_state
                    return self.get_state()

            self.rect = dict(self.committed_rect) if (from_last and self.committed_rect) else None
            self._pre_select = (self.sampler, self.contrast)
            await self._send({"cmd": "select_begin"})
            await self._send({"cmd": "sampler", "name": self.sampler})
            await self._send({"cmd": "contrast", "step": self.contrast})
            await self._send({"cmd": "mode", "mode": "preview"})
            self.state = "selecting"
            self._start_from_last = bool(from_last and self.committed_rect)
            if self.on_select_start is not None:
                try:
                    await self.on_select_start()
                except Exception as e:
                    logger.debug("on_select_start hook failed: %s", e)
            await self._spawn_overlay()
            logger.info("Screen selector opened (%s)", "from last box" if self._start_from_last else "at cursor")
            return self.get_state()

    async def update_rect(self, data: dict[str, Any]) -> dict[str, Any]:
        if self.state != "selecting":
            return self.get_state()
        try:
            rect = {k: float(data[k]) for k in ("x", "y", "w", "h", "sw", "sh")}
            rect["lw"] = float(data.get("lw") or 0)
            rect["lh"] = float(data.get("lh") or 0)
        except (KeyError, TypeError, ValueError):
            return self.get_state()
        self.rect = rect
        if "k" in data:
            try:
                self.scale_k = float(data["k"])
            except (TypeError, ValueError):
                pass
        if "contrast" in data:
            await self._apply_contrast(data["contrast"])
        sampler = data.get("sampler")
        if sampler in SAMPLERS and sampler != self.sampler:
            self.sampler = sampler
            await self._send({"cmd": "sampler", "name": sampler})
        await self._send({"cmd": "rect", **rect})
        return self.get_state()

    async def commit(self, kind: str) -> dict[str, Any]:
        """kind: "still" (left-click) or "stream" (right-click)."""
        if self.state != "selecting":
            return self.get_state()
        logger.info("Screen commit %s with rect %s", kind, self.rect)
        await self._push_scope()
        if self.rect is not None:
            await self._send({"cmd": "rect", **self.rect})
            self.committed_rect = dict(self.rect)
        if kind == "still":
            # Freeze the undimmed image on the panel FIRST; only then let KWin dim again.
            self._still_waiter = asyncio.get_running_loop().create_future()
            await self._send({"cmd": "mode", "mode": "still"})
            try:
                await asyncio.wait_for(self._still_waiter, timeout=1.5)
            except asyncio.TimeoutError:
                logger.warning("Still capture not confirmed by worker within 1.5 s")
            self._still_waiter = None
        await self._kill_overlay()
        await self.restore_dim()
        if self.sampler != self.cfg.sampler:
            self.cfg.sampler = self.sampler
            self._save_cfg = True
        if self.contrast != self.cfg.contrast:
            self.cfg.contrast = self.contrast
            self._save_cfg = True
        if kind == "still":
            self.state = "off"
            logger.info("Screen still captured")
        else:
            await self._send({"cmd": "mode", "mode": "idle" if self.paused else "stream"})
            self.state = "streaming"
            logger.info("Screen streaming started")
        return self.get_state()

    async def cancel(self) -> dict[str, Any]:
        if self._abort_starting():
            return self.get_state()
        if self.state != "selecting":
            return self.get_state()
        await self._kill_overlay()
        await self.restore_dim()
        if self._pre_select is not None:
            # Esc discards sampler/contrast tweaks made in this selection
            self.sampler, self.contrast = self._pre_select
            self._pre_select = None
            await self._send({"cmd": "sampler", "name": self.sampler})
            await self._send({"cmd": "contrast", "step": self.contrast})
        if self._reselect_from_stream and self.committed_rect is not None:
            await self._send({"cmd": "rect", **self.committed_rect})
            await self._send({"cmd": "mode", "mode": "idle" if self.paused else "stream"})
            self.state = "streaming"
            logger.info("Screen re-select cancelled; streaming continues")
        else:
            await self._send({"cmd": "mode", "mode": "cancel"})
            await self._send({"cmd": "capture_stop"})
            self.state = "off"
            logger.info("Screen selector cancelled")
        return self.get_state()

    async def stop(self) -> dict[str, Any]:
        if self._abort_starting():
            return self.get_state()
        if self.state == "selecting":
            return await self.cancel()
        if self.state == "streaming":
            await self._send({"cmd": "mode", "mode": "idle"})
            await self._send({"cmd": "capture_stop"})
            self.state = "off"
            logger.info("Screen streaming stopped (panel holds last image)")
        return self.get_state()

    async def _on_region_share(self, ev: dict[str, Any]) -> None:
        """The portal shared a region/window we cannot locate: ask again for the full screen."""
        stream = ev.get("stream") or [0, 0]
        logger.warning("Screen share is a %dx%d region, not the full screen; re-asking", stream[0], stream[1])
        was_selecting = self.state == "selecting"
        await self._kill_overlay()
        await self.restore_dim()
        await self._send({"cmd": "mode", "mode": "cancel" if was_selecting else "idle"})
        await self._send({"cmd": "capture_stop"})
        self.capture_state = "stopped"
        self.state = "off"
        try:
            TOKEN_PATH.unlink()
        except OSError:
            pass
        self.error = "shared a region/window; choose Full Screen in the dialog"
        if self.notify is not None:
            try:
                await self.notify(
                    "Lumitron screen mirror",
                    "KDE shared a region instead of the whole screen, so the box can't be located. "
                    "Pick the full screen (and Allow restoring) in the dialog.",
                )
            except Exception as e:
                logger.debug("notify failed: %s", e)
        if was_selecting:
            await asyncio.sleep(0.4)
            await self.select(from_last=False)

    async def _apply_contrast(self, value: Any) -> None:
        try:
            step = max(-CONTRAST_STEPS, min(CONTRAST_STEPS, int(round(float(value)))))
        except (TypeError, ValueError):
            return
        if step != self.contrast:
            self.contrast = step
            await self._send({"cmd": "contrast", "step": step})

    async def set_contrast(self, data: dict[str, Any]) -> dict[str, Any]:
        """Absolute ("value") or relative ("delta") contrast; works while streaming too."""
        if "delta" in data:
            try:
                target = self.contrast + int(data["delta"])
            except (TypeError, ValueError):
                return self.get_state()
        else:
            target = data.get("value", self.contrast)
        await self._apply_contrast(target)
        if self.state != "selecting" and self.contrast != self.cfg.contrast:
            # Outside the selector there's no commit to persist it, so save now
            self.cfg.contrast = self.contrast
            self._save_cfg = True
        return self.get_state()

    async def grab(self, host: str, timeout: float = 1.0) -> tuple[int, int, bytes] | None:
        """Grab the last sRGB frame sent to ``host`` from the running worker (None if unavailable)."""
        if not host or self._worker is None or self._worker.returncode is not None:
            return None
        self._req_seq += 1
        req_id = self._req_seq
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending_grabs[req_id] = fut
        await self._send({"cmd": "grab", "id": req_id, "host": host})
        try:
            ev = await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending_grabs.pop(req_id, None)
            return None
        if not ev.get("ok"):
            return None
        try:
            cols, rows = int(ev["cols"]), int(ev["rows"])
            rgb = base64.b64decode(str(ev["rgb"]))
        except Exception:
            return None
        if len(rgb) != cols * rows * 3:
            return None
        return cols, rows, rgb

    async def show(self, host: str, cols: int, rows: int, rgb: bytes, timeout: float = 5.0) -> dict[str, Any]:
        """Push a panel-sized sRGB frame to ``host`` via the worker, waiting for BPONG S readiness."""
        await self._ensure_worker()
        await self._push_scope()
        self._req_seq += 1
        req_id = self._req_seq
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending_shows[req_id] = fut
        await self._send({
            "cmd": "show",
            "id": req_id,
            "host": host,
            "cols": cols,
            "rows": rows,
            "rgb": base64.b64encode(rgb).decode("ascii"),
        })
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending_shows.pop(req_id, None)
            return {"ok": False, "error": "timed out waiting for the panel screen scene"}

    def force_off_sync(self) -> tuple[bool, bool]:
        """Synchronously set mirror state to 'off' without awaiting (for hold_screen_still handoff).
        Returns ``(was_selecting, was_active)`` so the caller can tear down overlay/capture after."""
        was_selecting = self.state == "selecting"
        was_active = self.state != "off"
        self._abort_starting()
        self.state = "off"
        return was_selecting, was_active

    async def cleanup_after_force_off(self, was_selecting: bool) -> None:
        if was_selecting:
            await self._kill_overlay()
            await self.restore_dim()

    def set_recent_config(self, *, save_on_click: bool | None = None, recent_keep: int | None = None) -> bool:
        changed = False
        if save_on_click is not None and bool(save_on_click) != self.cfg.save_on_click:
            self.cfg.save_on_click = bool(save_on_click)
            changed = True
        if recent_keep is not None:
            k = max(0, min(5, int(recent_keep)))
            if k != self.cfg.recent_keep:
                self.cfg.recent_keep = k
                changed = True
        if changed:
            self._save_cfg = True
        return changed

    async def dump(self) -> dict[str, Any]:
        """Diagnostics: write the current captured frame (with the crop drawn) to DUMP_PATH."""
        DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
        await self._send({"cmd": "dump", "path": str(DUMP_PATH)})
        return {**self.get_state(), "dump": str(DUMP_PATH)}

    async def _abort(self, why: str) -> None:
        await self._kill_overlay()
        await self.restore_dim()
        await self._send({"cmd": "mode", "mode": "idle"})
        self.state = "off"
        self.error = self.error or why

    def set_paused(self, paused: bool) -> None:
        """Pause streaming while the session is locked or suspending (panel keeps its image)."""
        paused = bool(paused)
        if paused == self.paused:
            return
        self.paused = paused
        if self.state == "streaming":
            asyncio.create_task(self._send({"cmd": "mode", "mode": "idle" if paused else "stream"}))
        elif self.state == "selecting" and paused:
            asyncio.create_task(self.cancel())

    def take_save_flag(self) -> bool:
        flag = self._save_cfg
        self._save_cfg = False
        return flag

    async def shutdown(self) -> None:
        await self._kill_overlay()
        await self.restore_dim()
        proc = self._worker
        self._worker = None
        if proc is not None and proc.returncode is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write(b'{"cmd": "quit"}\n')
                    await proc.stdin.drain()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def get_state(self) -> dict[str, Any]:
        cols, rows = self._dims
        return {
            "available": bool(self.cfg.enabled),
            "state": self.state,
            "paused": self.paused,
            "capture": self.capture_state,
            "error": self.error,
            "sampler": self.sampler,
            "samplers": list(SAMPLERS),
            "contrast": self.contrast,
            "panel": {"cols": cols, "rows": rows},
            "start_rect": self.committed_rect if self._start_from_last else None,
            "k": self.scale_k,
            "frame": self.frame_size,
            "stream": self.stream_info,
            "peers": self.peers,
            "stats": self.stats,
            "grid": self.grid,
            "dismiss_hud_on_select": self.cfg.dismiss_hud_on_select,
            "save_on_click": self.cfg.save_on_click,
            "recent_keep": self.cfg.recent_keep,
            "ts": time.time(),
        }
