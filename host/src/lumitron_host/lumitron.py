"""Lumitron panel controller: discovery, debounced config push, confirmed switching, leases, sleep.

Power ordering: once ``begin_sleep()`` runs, the in-flight step and all TCP 5008 work are
cancelled and refused until ``on_resume()`` so nothing reaches the panel after ``event sleep``.
HTTP handlers never talk UDP to the panel; they update daemon state and ``kick()`` the loop.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import lumitron_switch as sw
from .discovery import neighbour_ips, paced_sweep
from .lumitron_client import (
    SUPPORTED_PROTOS, TCP_PORT, UDP_PORT, LumitronClient, LumitronError, LumitronSuspended, Pong, parse_pong,
)
from .lumitron_config import (
    LUMITRON_CONFIG_PATH, ConfigStore, ConfigUnreadable, LumitronFile, PcSettings,
    load_lumitron_file, merge_panel_config,
)
from .lumitron_rules import (
    BLANK_SCENE, LOCK_IDLE_PRESENCE, RELEASE_FOR_S, SCREEN_ACTIVE_STATES, Inputs, Intent, LeaseKeeper, PreviewLease,
    resolve,
)
from .lumitron_state import (
    REPORTED_KEYS, STATE_PATH, LumitronApiMixin, describe_boot, load_state_cache, migrate_legacy_files, record_restart,
    save_state_cache,
)

# Wall time spent inside one _step(), added to its `now` (tests freeze it: their clock is virtual).
_elapsed_clock = time.monotonic

logger = logging.getLogger("lumitron_host.lumitron")
NOTIFY_SCENE = "picture"  # the panel's hidden share-code scene (protocol/PROTOCOL.md 5.2)

MOUSE_SCENE = "mouse"
TELEMETRY_SCENES = frozenset({"lava"})
AUDIO_SCENES = frozenset({"aurora"})
MARQUEE_SCENES = frozenset({"marquee"})
PROTOS = SUPPORTED_PROTOS  # see protocol/PROTOCOL.md (proto skew rule)
OK, REFUSED, LOST = "ok", "refused", "lost"

TICK_S, HEARTBEAT_S, LOST_AFTER = 0.25, 5.0, 3
PROBE_EVERY_S, SWEEP_FIRST_S, SWEEP_MAX_S = 3.0, 30.0, 300.0
PUSH_RETRY_S, CATALOG_RETRY_S, RETRY_S, RELOAD_CHECK_S = 30.0, 30.0, 1.0, 1.0
DIAG_RETRY_S = 30.0
TEMP_REFRESH_S = 60.0   # live chip temperature for the Manager (the panel samples it every 30 s)
HEALTH_KEEP_S = 24 * 3600.0  # temperature / memory history kept for the Manager
POST_PUSH_HOLD_S, POST_RELEASE_HOLD_S, SWITCH_FRESH_S = 2.0, 1.5, 0.5


class LumitronController(LumitronApiMixin):
    """Keeps one Lumitron panel in step with the daemon (runs inside LGC6Daemon)."""

    def __init__(
        self,
        get_inputs: Callable[[], Inputs],
        config_path: Path = LUMITRON_CONFIG_PATH,
        state_path: Path = STATE_PATH,
        udp_port: int = UDP_PORT,
        tcp_port: int = TCP_PORT,
    ):
        self.get_inputs = get_inputs
        self.config_path, self.state_path = config_path, state_path
        migrate_legacy_files(config_path, state_path)
        self.file = load_lumitron_file(config_path)
        self._file_sig = self._signature()
        self.client = LumitronClient(self.file.pc.token, udp_port, tcp_port)
        self.client.on_pong = self._on_pong
        self.keeper = LeaseKeeper(self.file.pc.lease_s)
        self.store = ConfigStore(config_path)
        self.cache = load_state_cache(state_path)
        self.manual: dict[str, dict[str, Any]] = self._load_manual()

        self.host: str | None = None
        self.pong: Pong | None = None
        self.boot_id: int | None = None
        self._unpaired_panel: tuple[str, str, float] | None = None
        self.panel: dict[str, Any] = {}
        self.diag: dict[str, Any] | None = None  # the panel's `diag` reply for this boot (None: not read / older firmware)
        self._diag_boot: int | None = None       # boot_id that `diag` was read (or given up) for
        # (time, temp_c, heap, exec_largest) per `diag` read, last HEALTH_KEEP_S: the Manager's history charts.
        # Kept across panel reboots (a leak shows as a slide, then a reset); not saved: starts empty with the app.
        self.health_log: list[tuple[float, Any, Any, Any]] = []
        # What the PC last saw the panel do ({boot_id, scene, pending, switch}), and that view of the boot before
        # a reboot: the scene a restart happened in when the panel's own record is missing (older boot, power cut)
        self._last_seen: dict[str, Any] = {}
        self._prev_seen: dict[str, Any] | None = None
        self.suspended = self.started = self._stopping = self._force_push = False
        self.still_until = self._next_poll = self._next_probe = self._next_reload_check = self._push_after = 0.0
        self._next_sweep = time.monotonic() + PROBE_EVERY_S
        self._sweep_every, self._state_at, self._fails = SWEEP_FIRST_S, float("-inf"), 0
        self.last_error = self.push_error = ""
        self._logged: set[str] = set()
        self._task = self._step_task = self._sweep_task = self._sleep_req = None
        self._kick = asyncio.Event()
        self.switch, self._preview = sw.Switcher(), PreviewLease()
        self._want_lease = self._revert = self._mouse_want = self._telemetry_want = self._audio_want = self._marquee_want = None
        self.on_mouse_want: Callable[[bool], Awaitable[None]] | None = None
        self.on_telemetry_want: Callable[[bool], Awaitable[None]] | None = None
        self.on_audio_want: Callable[[bool], Awaitable[None]] | None = None
        self.on_marquee_want: Callable[[bool], Awaitable[None]] | None = None
        self.on_marquee_sync: Callable[[], None] | None = None
        self._tcp_lock, self._config_lock = asyncio.Lock(), asyncio.Lock()
        self._tcp_tasks: set[asyncio.Future[Any]] = set()
        self._sleep_cancelled: set[asyncio.Future[Any]] = set()
        self._hold: dict[str, float] = {}
        self._reset_session()

    @property
    def pc(self) -> PcSettings:
        return self.file.pc

    def _reset_session(self) -> None:
        self.keeper.reset()
        self._preview.reset()
        self._presence_sent: str | None = None
        self._away_sent: bool | None = None
        self._hold.clear()
        self._need_resume, self._blank_unsupported = True, False
        self.caps: dict[str, bool | None] = {"scenes": None, "check_config": None, "get_config": None}
        self.catalog: list[dict[str, Any]] | None = None
        self._catalog_key: tuple[Any, Any] | None = None
        self.diag = None       # a new session (lost / switched / rebooted panel): read `diag` again
        self._diag_boot = None
        self.temp_at: float | None = None  # wall-clock time of the last temperature in `diag`

    def _warn_once(self, key: str, msg: str, *args: Any) -> None:
        if key not in self._logged:
            self._logged.add(key)
            logger.warning(msg, *args)

    # ------------------------------------------------------------------ lifecycle & sleep
    async def start(self) -> None:
        if self.file.error:
            logger.warning("Lumitron: %s", self.file.error)
        if not self.pc.enabled:
            logger.info("Lumitron control disabled in %s", self.config_path)
            return
        await self.client.open()
        self.started = True
        self._task = asyncio.create_task(self._run())
        logger.info("Lumitron control started (host=%s, lease=%.0fs)", self.pc.host, self.pc.lease_s)

    async def stop(self) -> None:
        self._stopping = True
        tasks = [t for t in (self._task, self._step_task, self._sweep_task, self._sleep_req, *self._tcp_tasks)
                 if t is not None]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._task = self._step_task = self._sweep_task = self._sleep_req = None
        self.client.close()

    def kick(self) -> None:
        self._kick.set()

    def note_screen_still(self) -> None:
        if self.pc.still_hold_s > 0:
            self.still_until = time.monotonic() + self.pc.still_hold_s
            self.kick()

    def hold_screen_still(self, stop_mirror_sync: Callable[[], None] | None = None) -> float:
        """Synchronously hold the screen scene for a loaded image and end any live mirror state
        with no await in between (so the control loop never sees 'mirror off, no hold' and blinks)."""
        hold = float(self.pc.still_hold_s) if self.pc.still_hold_s > 0 else 600.0
        self.still_until = time.monotonic() + hold
        if stop_mirror_sync is not None:
            stop_mirror_sync()
        self.kick()
        return self.still_until

    def request_fresh_poll(self) -> None:
        self._next_poll = 0.0
        self.kick()

    def force_push(self) -> None:
        self._force_push = True
        self._push_after = self._next_reload_check = 0.0
        self.kick()

    def begin_sleep(self) -> None:
        """Synchronously silence the loop and cancel in-flight TCP work before ``event sleep``."""
        self.suspended = self._need_resume = True
        self._hold.pop("resume", None)
        self.still_until = 0.0
        self.switch.abort("the system is suspending", sw.LOST, count=False)
        self._preview.clear()
        for t in self._tcp_tasks:
            if not t.done():
                self._sleep_cancelled.add(t)
        for t in (self._step_task, self._sweep_task, *self._tcp_tasks):
            if t is not None and not t.done():
                t.cancel()

    async def on_sleep(self, kind: str = "sleep") -> bool:
        """Drop the panel to the USB rail now; bounded by ``pc.sleep_ack_timeout_s``."""
        self.begin_sleep()
        await self._sync_telemetry()
        await self._sync_audio()
        await self._sync_marquee()
        host = self.host
        if host is None or not self.started:
            return False
        budget, tries = self.pc.sleep_ack_timeout_s, 4
        req = asyncio.create_task(
            self.client.request(host, "event", timeout=budget / tries, tries=tries, name=kind)
        )
        self._sleep_req = req
        done, _ = await asyncio.wait({req}, timeout=budget + 0.05)
        if self._sleep_req is req:
            self._sleep_req = None
        if req not in done:
            req.cancel()
            logger.warning("Lumitron did not ack %s event within %.1fs", kind, budget)
            return False
        if req.cancelled():
            logger.info("Lumitron %s event superseded by resume", kind)
            return False
        if (exc := req.exception()) is not None:
            logger.warning("Lumitron did not ack %s event: %s", kind, exc)
            return False
        r = req.result()
        ok = bool(r.get("ok")) and r.get("rail") == "usb"
        logger.info("Lumitron %s event %s (rail=%s)", kind, "acked" if ok else "refused", r.get("rail"))
        return ok

    def on_resume(self) -> None:
        if self._sleep_req is not None and not self._sleep_req.done():
            self._sleep_req.cancel()
        self.suspended, self._need_resume = False, True
        self.keeper.stale()
        self._presence_sent = None
        self._away_sent = None
        self._hold.clear()
        self._next_poll = 0.0
        self.kick()

    # ------------------------------------------------------------------ discovery
    def _on_pong(self, ip: str, pong: Pong) -> None:
        if self.pc.device_id and pong.device_id != self.pc.device_id:
            if pong.device_id and pong.proto in PROTOS:
                self._unpaired_panel = (pong.device_id, ip, time.monotonic())
            return
        if self.pc.fixed_host and ip != self.pc.fixed_host:
            return
        if pong.proto not in PROTOS:
            self._warn_once(
                f"proto {ip} {pong.proto}",
                "Lumitron at %s speaks protocol %d (want one of %s); ignoring", ip, pong.proto, PROTOS,
            )
            return
        if self.host is not None:
            if self.host == ip:
                self.pong = pong
            return
        self._unpaired_panel = None
        self.host, self.pong, self._fails, self._next_poll, self._sweep_every = ip, pong, 0, 0.0, SWEEP_FIRST_S
        logger.info("Discovered Lumitron coordinator %s at %s (%dx%d, boot %d)",
                    pong.device_id, ip, pong.cols, pong.rows, pong.boot_id)
        self.kick()

    def _candidates(self) -> list[str]:
        if self.pc.fixed_host:
            return [self.pc.fixed_host]
        last = self.cache.get("last_host")
        cands = [last] if isinstance(last, str) else []
        return cands + [ip for ip in neighbour_ips() if ip not in cands]

    def _search(self, now: float) -> None:
        cands: list[str] | None = None
        if now >= self._next_probe:
            self._next_probe = now + PROBE_EVERY_S
            cands = self._candidates()
            for ip in cands:
                self.client.ping(ip)
        if self.pc.fixed_host is None and now >= self._next_sweep and (self._sweep_task is None or self._sweep_task.done()):
            self._next_sweep = now + self._sweep_every
            self._sweep_every = min(SWEEP_MAX_S, self._sweep_every * 2)
            self._sweep_task = asyncio.create_task(paced_sweep(
                self.client.ping,
                skip=cands if cands is not None else self._candidates(),
                should_stop=lambda: self.host is not None or self.suspended or self._stopping,
            ))

    def _lost(self, why: str) -> None:
        logger.info("Lumitron at %s lost (%s); searching", self.host, why)
        self.switch.abort(f"the panel was lost ({why})", sw.LOST)
        self.host, self.panel, self._state_at, self._fails = None, {}, float("-inf"), 0
        self._next_probe, self._next_sweep, self._sweep_every = 0.0, time.monotonic() + PROBE_EVERY_S, SWEEP_FIRST_S
        self._reset_session()

    # ------------------------------------------------------------------ main loop & reload
    async def _run(self) -> None:
        while not self._stopping:
            if not self.suspended:
                self._step_task = asyncio.create_task(self._step(time.monotonic()))
                await asyncio.wait({self._step_task})
                t, self._step_task = self._step_task, None
                if not t.cancelled() and t.exception() is not None:
                    logger.error("Lumitron control step failed", exc_info=t.exception())
            try:
                await asyncio.wait_for(self._kick.wait(), sw.SWITCH_POLL_S if self.switch.busy else TICK_S)
            except asyncio.TimeoutError:
                pass
            self._kick.clear()

    def _reload_file(self, now: float) -> None:
        if now < self._next_reload_check:
            return
        self._next_reload_check = now + RELOAD_CHECK_S
        if (sig := self._signature()) != self._file_sig:
            self._file_sig = sig
            self._adopt_file(load_lumitron_file(self.config_path))

    def _adopt_file(self, new: LumitronFile, *, log: bool = True) -> None:
        old = self.file
        if new.unreadable:
            logger.warning("Lumitron: %s (keeping the previous settings)", new.error)
            self.file = LumitronFile(
                old.pc, None, None, new.error, unreadable=True,
                selection=old.selection, selection_overlays=old.selection_overlays, settings=old.settings,
            )
            return
        self.file = new
        if new.error:
            logger.warning("Lumitron: %s", new.error)
        if new.pc.token != old.pc.token:
            self.client.token = new.pc.token
            self._logged.clear()
        if new.pc != old.pc:
            self.keeper.lease_s = new.pc.lease_s
            self.keeper.stale()
            self._hold.clear()
        self._push_after = 0.0
        if self.host is not None and (
            (new.pc.fixed_host and new.pc.fixed_host != self.host)
            or (new.pc.device_id and self.pong is not None and self.pong.device_id != new.pc.device_id)
        ):
            self._lost("lumitron.json now names a different panel")
        elif self.host is None and new.pc != old.pc:
            self._next_probe = 0.0
            self._next_sweep = 0.0
            self._sweep_every = SWEEP_FIRST_S
        if log:
            logger.info("Reloaded %s", self.config_path)

    def wants_mouse(self) -> bool:
        return self.pc.enabled and self.file.selection == MOUSE_SCENE

    def active_scene(self) -> str | None:
        scene = self.panel.get("playing") or self.panel.get("scene")
        if isinstance(scene, str) and scene:
            return scene
        return self.file.selection

    def wants_telemetry(self) -> bool:
        return bool(
            self.pc.enabled
            and not self.suspended
            and self.host is not None
            and self.active_scene() in TELEMETRY_SCENES
        )

    def wants_audio(self) -> bool:
        return bool(
            self.pc.enabled
            and not self.suspended
            and self.host is not None
            and self.active_scene() in AUDIO_SCENES
        )

    def marquee_overlay_on(self) -> bool:
        ov = self.file.selection_overlays.get("marquee")
        if ov is not None:
            return bool(ov)
        rep_ov = self.panel.get("overlays")
        return bool(isinstance(rep_ov, dict) and rep_ov.get("marquee"))

    def wants_marquee(self) -> bool:
        return bool(
            self.pc.enabled
            and not self.suspended
            and self.host is not None
            and (self.marquee_overlay_on() or self.active_scene() in MARQUEE_SCENES)
        )

    async def _sync_mouse(self) -> None:
        want = self.wants_mouse()
        if self.on_mouse_want is None or want == self._mouse_want:
            return
        try:
            await self.on_mouse_want(want)
        except Exception as e:
            logger.warning("Lumitron: mouse streaming %s failed: %s", "start" if want else "stop", e)
            return
        self._mouse_want = want
        logger.info("Lumitron: mouse streaming %s (selection %r)", "on" if want else "off", self.file.selection)

    async def _sync_telemetry(self) -> None:
        want = self.wants_telemetry()
        if self.on_telemetry_want is None or want == self._telemetry_want:
            return
        try:
            await self.on_telemetry_want(want)
        except Exception as e:
            logger.warning("Lumitron: telemetry streaming %s failed: %s", "start" if want else "stop", e)
            return
        self._telemetry_want = want
        logger.info("Lumitron: telemetry streaming %s (scene %r)", "on" if want else "off", self.active_scene())

    async def _sync_audio(self) -> None:
        want = self.wants_audio()
        if self.on_audio_want is None or want == self._audio_want:
            return
        try:
            await self.on_audio_want(want)
        except Exception as e:
            logger.warning("Lumitron: audio streaming %s failed: %s", "start" if want else "stop", e)
            return
        self._audio_want = want
        logger.info("Lumitron: audio streaming %s (scene %r)", "on" if want else "off", self.active_scene())

    async def _sync_marquee(self) -> None:
        want = self.wants_marquee()
        if self.on_marquee_want is None or want == self._marquee_want:
            return
        try:
            await self.on_marquee_want(want)
        except Exception as e:
            logger.warning("Lumitron: marquee streaming %s failed: %s", "start" if want else "stop", e)
            return
        self._marquee_want = want
        logger.info("Lumitron: marquee streaming %s (scene %r)", "on" if want else "off", self.active_scene())

    async def _step(self, now: float) -> None:
        self._reload_file(now)
        await self._sync_mouse()
        await self._sync_telemetry()
        await self._sync_audio()
        await self._sync_marquee()
        if self.suspended or not self.pc.enabled:
            return
        if self.host is None:
            self._search(now)
            return
        host = self.host
        inp_away = self.current_inputs().away
        if self.panel and self._fails == 0 and isinstance(inp_away, bool) and inp_away != self._away_sent:
            self._next_poll = 0.0
        if now >= self._next_poll and not await self._poll(host, now):
            await self._sync_telemetry()
            await self._sync_audio()
            await self._sync_marquee()
            return
        if not self.panel:
            return
        if self._need_resume:
            if self._held("resume", now):
                return
            if await self._send(host, "event", name="resume") != OK:
                self._hold["resume"] = now + RETRY_S
                return
            self._need_resume = False
            self.keeper.stale()
            self._next_poll = 0.0
            await self._sync_telemetry()
            await self._sync_audio()
            await self._sync_marquee()
            return
        t0 = _elapsed_clock()
        if self.boot_id is not None and self._diag_boot != self.boot_id and not self._held("diag", now):
            await self._read_diag(host, now)
            if self.suspended or self.host != host:
                await self._sync_telemetry()
                await self._sync_audio()
                await self._sync_marquee()
                return
        elif (self.diag is not None and self._diag_boot == self.boot_id and not self.switch.busy
              and not self._held("temp", now)):
            await self._refresh_temp(host, now)  # not mid-switch: the panel may be busy loading a scene
            if self.suspended or self.host != host:
                await self._sync_telemetry()
                await self._sync_audio()
                await self._sync_marquee()
                return
        for stage in (self._maybe_push, self._maybe_refresh_catalog, self._apply_intent,
                      self._lease_preview, self._drive_switch):
            await stage(host, now + (_elapsed_clock() - t0))
            if self.suspended or self.host != host:
                await self._sync_telemetry()
                await self._sync_audio()
                await self._sync_marquee()
                return
        await self._sync_telemetry()
        await self._sync_audio()
        await self._sync_marquee()

    # ------------------------------------------------------------------ panel I/O
    async def _poll(self, host: str, now: float) -> bool:
        self._next_poll = now + (sw.SWITCH_POLL_S if self.switch.busy else HEARTBEAT_S)
        inp = self.current_inputs() if self.started else Inputs()
        args = {"away": inp.away} if isinstance(inp.away, bool) else {}
        try:
            st = await self.client.request(host, "state", **args)
        except LumitronError as e:
            self.last_error = str(e)
            if self.switch.busy and now - self._state_at < sw.SWITCH_TIMEOUT_S:
                return False  # panel stops answering UDP while loading/compiling a scene
            self._fails += 1
            if self.switch.busy:
                self._switch_ended(self.switch.abort(f"link lost ({e})", sw.LOST), now)
            if self._fails >= LOST_AFTER:
                self._lost(str(e))
            return False
        self._fails = 0
        self._on_state(st, now)
        if st.get("ok") and isinstance(inp.away, bool):
            self._away_sent = inp.away
        return True

    def _on_state(self, st: dict[str, Any], now: float) -> None:
        if not st.get("ok"):
            err = str(st.get("error", "state refused"))
            self.last_error, self.panel = err, {}
            if self.switch.busy:
                self._switch_ended(self.switch.abort(f"state refused: {err}", sw.LOST), now)
            self._warn_once(err, "Lumitron at %s refused state: %s", self.host, err)
            return
        self.last_error = ""  # the link works again: an old error (or another panel's "bad token") no longer applies
        if "v" in st and st["v"] not in PROTOS:  # e.g. a fixed host whose firmware was upgraded
            self._warn_once(
                f"v {self.host} {st['v']}",
                "Lumitron at %s replies with protocol %s (want one of %s); update the host",
                self.host, st["v"], PROTOS,
            )
        boot = st.get("boot_id")
        rebooted = self.boot_id is not None and boot != self.boot_id
        prev_ov_mq = bool((self.panel.get("overlays") or {}).get("marquee")) if isinstance(self.panel, dict) else False
        if rebooted:
            logger.info("Lumitron rebooted (boot %s -> %s): resume + re-sending leases", self.boot_id, boot)
            self._prev_seen = self._seen_scene(self.boot_id)
            self._reset_session()
        self.boot_id = boot if isinstance(boot, int) else None
        self.panel, self._state_at = st, now
        sc, sr = st.get("cols"), st.get("rows")
        if (self.pong is not None and isinstance(sc, int) and isinstance(sr, int)
                and not isinstance(sc, bool) and not isinstance(sr, bool)
                and sc > 0 and sr > 0 and (self.pong.cols, self.pong.rows) != (sc, sr)):
            self.pong = Pong(sc, sr, self.pong.boot_id, self.pong.device_id, self.pong.proto)
        cur_ov_mq = bool((st.get("overlays") or {}).get("marquee")) if isinstance(st.get("overlays"), dict) else False
        if (rebooted or (cur_ov_mq and not prev_ov_mq)) and self.on_marquee_sync is not None:
            self.on_marquee_sync()
        # A switch still marked busy across a reboot belonged to the old boot (switch.check aborts it below)
        self._last_seen = {"boot_id": self.boot_id, "scene": st.get("playing") or st.get("scene"),
                           "pending": st.get("pending"),
                           "switch": self.switch.target if self.switch.busy and not rebooted else None}
        if self.cache.get("last_host") != self.host:
            self.cache["last_host"] = self.host
            save_state_cache(self.cache, self.state_path)
        if self.switch.busy and (outcome := self.switch.check(st, now)) is not None:
            self._switch_ended(outcome, now)

    async def _read_diag(self, host: str, now: float) -> None:
        """Once per panel boot: log why it (re)started and how warm its chip ran (firmware lumitron_diag)."""
        boot = self.boot_id
        try:
            r = await self.client.request(host, "diag")
        except LumitronError as e:
            logger.debug("Lumitron diag failed: %s", e)
            self._hold["diag"] = now + DIAG_RETRY_S
            return
        if self.host != host or self.boot_id != boot:
            return  # another panel or another boot by now: read it again for that one
        if not r.get("ok"):
            err = str(r.get("error", ""))
            if "unknown cmd" in err:  # older firmware: don't ask again this boot
                self._diag_boot = boot
            else:
                self._hold["diag"] = now + DIAG_RETRY_S
            logger.debug("Lumitron diag unavailable: %s", err)
            return
        self._diag_boot = boot
        self.diag = {k: r.get(k) for k in ("boot", "temp_c", "max_c", "up_s", "heap", "exec_largest",
                                           "dram_free", "dram_largest")}
        self.temp_at = time.time()
        self._sample_health()
        self._hold["temp"] = now + TEMP_REFRESH_S
        b = self.diag.get("boot")
        prev, self._prev_seen = self._prev_seen, None
        # The panel kept no record (older firmware without the key, or RTC memory wiped by a power cut): use what
        # the PC saw. An explicit null with RTC memory intact means no scene had started: keep it.
        if (isinstance(b, dict) and not b.get("prev_scene") and prev is not None
                and ("prev_scene" not in b or b.get("prev_up_s") is None)):
            self.diag["boot"] = b = dict(b, prev_scene=prev)
        logger.info("Lumitron %s %s", self._device(), describe_boot(self.diag))
        if isinstance(boot, int) and (tally := record_restart(self.cache, self._device(), boot, self.diag,
                                                              self.panel.get("version"))) is not None:
            save_state_cache(self.cache, self.state_path)
            logger.info("Lumitron unexpected restarts by scene (last %d): %s", sum(tally.values()),
                        ", ".join(f"{k} {v}" for k, v in tally.items()))

    async def _refresh_temp(self, host: str, now: float) -> None:
        """Every TEMP_REFRESH_S after the boot's `diag`: the panel's latest chip temperature, its hottest since boot
        and its uptime, for the Manager's live readout. Nothing logged or tallied: that is once per boot."""
        self._hold["temp"] = now + TEMP_REFRESH_S
        boot = self.boot_id
        try:
            r = await self.client.request(host, "diag")
        except LumitronError as e:
            logger.debug("Lumitron temperature read failed: %s", e)
            return
        if self.host != host or self.boot_id != boot or self.diag is None or not r.get("ok"):
            return
        for k in ("temp_c", "max_c", "up_s", "heap", "exec_largest", "dram_free", "dram_largest"):
            self.diag[k] = r.get(k)
        self.temp_at = time.time()
        self._sample_health()

    def _sample_health(self) -> None:
        d, t = self.diag or {}, self.temp_at or time.time()
        log = self.health_log
        log.append((t, d.get("temp_c"), d.get("heap"), d.get("exec_largest")))
        cut = t - HEALTH_KEEP_S
        while log and log[0][0] < cut:
            log.pop(0)

    def _seen_scene(self, boot_id: int | None) -> dict[str, Any] | None:
        """The PC's view of the scene boot `boot_id` was in, as a diag scene record (source "pc")."""
        ls = self._last_seen
        if boot_id is None or ls.get("boot_id") != boot_id:
            return None
        scene, target = ls.get("scene"), ls.get("switch") or ls.get("pending")
        if isinstance(target, str) and target and target != scene:
            return {"name": target, "stage": "switch", "from": scene if isinstance(scene, str) else None, "source": "pc"}
        if isinstance(scene, str) and scene:
            return {"name": scene, "stage": "play", "from": None, "source": "pc"}
        return None

    async def _send(self, host: str, cmd: str, **args: Any) -> str:
        if self.suspended:
            return LOST
        try:
            r = await self.client.request(host, cmd, **args)
        except LumitronError as e:
            self.last_error = str(e)
            return LOST
        if self.host != host:
            return LOST
        if r.get("ok"):
            return OK
        err = f"{cmd} {args}: {r.get('error')}"
        self.last_error = err
        self._warn_once(err, "Lumitron refused %s", err)
        return REFUSED

    def _held(self, kind: str, now: float) -> bool:
        return now < self._hold.get(kind, 0.0)

    async def _tcp_call(self, fn: Callable[[], Any]) -> dict[str, Any]:
        if self.suspended:
            raise LumitronSuspended("system is suspending")
        async with self._tcp_lock:
            if self.suspended:
                raise LumitronSuspended("system is suspending")
            task = asyncio.ensure_future(fn())
            self._tcp_tasks.add(task)
            try:
                return await task
            except asyncio.CancelledError:
                cur = asyncio.current_task()
                if task in self._sleep_cancelled and (cur is None or not cur.cancelling()):
                    raise LumitronSuspended("cancelled by suspend") from None
                raise
            finally:
                self._tcp_tasks.discard(task)
                self._sleep_cancelled.discard(task)

    # ------------------------------------------------------------------ config push & catalogue
    def _device(self) -> str:
        return self.panel.get("device_id") or (self.pong.device_id if self.pong else "?")

    def _push_due(self) -> bool:
        if self.file.panel_body is None:
            return False
        if self._force_push:
            return True
        rec = self.cache.get("pushed", {}).get(self._device(), {})
        return not (rec.get("sha") == self.file.sha and rec.get("hash") == self.panel.get("config_hash"))

    def _push_failed(self, now: float, why: str) -> None:
        self._push_after = now + PUSH_RETRY_S
        self.last_error = self.push_error = why
        logger.warning("Lumitron %s", why)

    async def _check_config(self, host: str, body: bytes) -> tuple[str, str]:
        if self.caps.get("check_config") is False:
            return "unsupported", ""
        try:
            r = await self._tcp_call(lambda: self.client.check_config(host, body))
        except (LumitronSuspended, asyncio.CancelledError):
            raise
        except (LumitronError, OSError, asyncio.TimeoutError, ValueError) as e:
            return "error", str(e) or ("the panel did not answer the config check in time"
                                       if isinstance(e, (asyncio.TimeoutError, TimeoutError)) else type(e).__name__)
        if r.get("ok"):
            self.caps["check_config"] = True
            return "ok", ""
        err = str(r.get("error") or "refused")
        if "unknown cmd" in err:
            self.caps["check_config"] = False
            return "unsupported", ""
        return "refused", err

    async def _maybe_push(self, host: str, now: float) -> None:
        f = self.file
        if self.push_error and not self._push_due():
            self.push_error = ""
        if f.panel_body is None or now < self._push_after or self.switch.busy or not self._push_due() or self._tcp_lock.locked():
            return
        if not f.selection:
            # A config without selection.scene would send the panel to its default scene. Adopt the one it
            # plays now (set at provisioning, e.g. the gift wordmark) and push that on the next pass; wait
            # while the panel hasn't reported it yet.
            sel = self.panel.get("selection")
            scene = sel.get("scene") if isinstance(sel, dict) else sel
            if isinstance(scene, str) and scene:
                try:
                    async with self._config_lock:
                        self._write_selection(scene)
                except (ConfigUnreadable, OSError) as e:
                    self._push_failed(now, f"could not keep the panel's scene: {e}")
                    return
                logger.info("Lumitron config had no scene; keeping the panel's %s", scene)
            return
        dev = self._device()
        rec = self.cache.get("pushed", {}).get(dev, {})
        panel_hash = self.panel.get("config_hash")
        if (
            not self._force_push
            and rec.get("sha") == f.sha
            and rec.get("hash") is not None
            and panel_hash is not None
            and panel_hash != rec.get("hash")
            and self.caps.get("get_config") is not False
        ):
            if await self._pull_panel_config(host, dev, panel_hash, now):
                return
        held = self.keeper.sent.get("scene")
        if held is not None and self.resolve_now(self.current_inputs()).scene != held[0]:
            if await self._send(host, "release") == LOST:
                return
            self.panel["scene"] = None
            self.keeper.mark_released("scene")
        dev = self._device()
        forced, self._force_push = self._force_push, False
        body = f.panel_body
        try:
            status, detail = await self._check_config(host, body)
            if status in ("refused", "error"):
                detail = detail or "the panel gave no reason"
                why = f"config push refused by the panel check: {detail}" if status == "refused" else f"config push failed: {detail}"
                self._push_failed(now, why)
                return
            r = await self._tcp_call(lambda: self.client.push_config(host, body))
        except (asyncio.CancelledError, LumitronSuspended) as e:
            self._force_push = forced
            if isinstance(e, asyncio.CancelledError):
                raise
            return
        except (LumitronError, OSError, asyncio.TimeoutError, ValueError) as e:
            # some errors (a timeout) have no message: name them instead of an empty "failed:"
            why = str(e) or ("the panel did not answer in time" if isinstance(e, (asyncio.TimeoutError, TimeoutError))
                             else type(e).__name__)
            self._push_failed(now, f"config push failed: {why}")
            return
        if not r.get("ok"):
            self._push_failed(now, f"config push refused: {r.get('error')}")
            return
        self.push_error = ""
        self.cache.setdefault("pushed", {})[dev] = {"sha": f.sha, "hash": r.get("hash")}
        save_state_cache(self.cache, self.state_path)
        self.panel["config_hash"] = r.get("hash")
        self.keeper.mark_released("scene")
        self._hold["scene"] = now + POST_PUSH_HOLD_S
        self._next_poll = min(self._next_poll, now + POST_PUSH_HOLD_S)
        if self.on_marquee_sync is not None:
            self.on_marquee_sync()
        logger.info("Pushed %s to Lumitron %s (hash %s)", self.config_path.name, dev, r.get("hash"))

    async def _pull_panel_config(self, host: str, dev: str, panel_hash: str, now: float) -> bool:
        """Pull panel-side lumitron.json edits (e.g. from the phone web remote) and merge into local file.
        Returns True when handled (pulled or deferred), False to fall through to pushing local config."""
        try:
            r = await self._tcp_call(lambda: self.client.get_config(host))
        except (asyncio.CancelledError, LumitronSuspended) as e:
            if isinstance(e, asyncio.CancelledError):
                raise
            return True
        except (LumitronError, OSError, asyncio.TimeoutError, ValueError) as e:
            logger.debug("Lumitron get_config failed: %s", e)
            self._push_after = now + PUSH_RETRY_S
            return True
        if not r.get("ok"):
            err = str(r.get("error") or "")
            if "unknown cmd" in err:
                self.caps["get_config"] = False
                return False  # older firmware without get_config: keep legacy push behavior
            self._push_after = now + PUSH_RETRY_S
            return True
        self.caps["get_config"] = True
        p_cfg = r.get("config")
        if not isinstance(p_cfg, dict) or not p_cfg:
            return False
        got_hash = r.get("hash") or panel_hash
        try:
            async with self._config_lock:
                cur = self.store.load_writable()
                merged = merge_panel_config(cur, p_cfg)
                self.store.write(merged)
                self.file = load_lumitron_file(self.config_path)
                self._file_sig = self._signature()
        except (ConfigUnreadable, OSError, ValueError) as e:
            self._push_failed(now, f"could not save panel config changes: {e}")
            return True
        self.push_error = ""
        self.cache.setdefault("pushed", {})[dev] = {"sha": self.file.sha, "hash": got_hash}
        save_state_cache(self.cache, self.state_path)
        self.panel["config_hash"] = got_hash
        if self.on_marquee_sync is not None:
            self.on_marquee_sync()
        logger.info("Pulled config changes from Lumitron %s (hash %s)", dev, got_hash)
        return True

    async def _maybe_refresh_catalog(self, host: str, now: float) -> None:
        # scenes_hash: the panel's scene names changed (PROTOCOL.md 4.1); older firmware leaves it out
        key = (self.boot_id, self.panel.get("config_hash"), self.panel.get("scenes_hash"))
        if key == self._catalog_key or self._held("catalog", now) or self._tcp_lock.locked():
            return
        try:
            r = await self._tcp_call(lambda: self.client.scenes(host))
        except LumitronSuspended:
            return
        except (LumitronError, OSError, asyncio.TimeoutError, ValueError) as e:
            self._hold["catalog"] = now + CATALOG_RETRY_S
            logger.debug("Lumitron scenes failed: %s", e)
            return
        if r.get("ok") and isinstance(r.get("scenes"), list):
            self.catalog = [s for s in r["scenes"] if isinstance(s, dict) and isinstance(s.get("name"), str)]
            self.caps.update(scenes=True, check_config=True)
        elif "unknown cmd" in str(r.get("error", "")):
            self.catalog = None
            self.caps.update(scenes=False, check_config=False)
        else:
            self._hold["catalog"] = now + CATALOG_RETRY_S
            return
        self._catalog_key = key

    # ------------------------------------------------------------------ leases & preview
    def current_inputs(self) -> Inputs:
        inp = self.get_inputs()
        still = time.monotonic() < self.still_until
        if inp.screen_state in SCREEN_ACTIVE_STATES or inp.presence in LOCK_IDLE_PRESENCE:
            self.still_until = 0.0
            still = False
        return Inputs(inp.presence, inp.screen_state, inp.screen_paused, still, inp.away)

    def resolve_now(self, inp: Inputs | None = None) -> Intent:
        if inp is None:
            inp = self.current_inputs() if self.started else Inputs()
        names = self.scene_names()
        blank_ok = not self._blank_unsupported and (names is None or BLANK_SCENE in names)
        dim = self.active_manual().get("dim")
        return resolve(self.pc, inp, None if dim is None else float(dim["level"]), blank_ok)

    async def _apply_intent(self, host: str, now: float) -> None:
        inp = self.current_inputs()
        intent, lease = self.resolve_now(inp), self.pc.lease_s
        if inp.presence != self._presence_sent and not self._held("presence", now):
            res = await self._send(host, "event", name="presence", value=inp.presence)
            if res == OK:
                self._presence_sent = inp.presence
            else:
                self._hold["presence"] = now + (RETRY_S if res == LOST else self.keeper.renew_s)

        scenes, want_scene = self.scene_names(), intent.scene
        if want_scene is not None and scenes is not None and want_scene not in scenes:
            self._warn_once(f"unknown scene {want_scene}", "Lumitron has no %r scene (has %s)", want_scene, scenes)
            want_scene = None
        self._want_lease = want_scene
        plan = None if self._held("scene", now) else self.keeper.plan("scene", want_scene, now)
        if plan is not None:
            action, name = plan
            if action == "send":
                res = await self._send(host, "play", scene=name, for_s=lease)
                if res == LOST:
                    self._hold["scene"] = now + RETRY_S
                elif res == REFUSED and name == BLANK_SCENE and not self._blank_unsupported:
                    self._blank_unsupported = True
                    logger.warning("Lumitron refused the blank scene; lock / idle falls back to dim 0")
                    self.keeper.mark_released("scene")
                else:
                    self.keeper.mark_sent("scene", name, now)
                    if res == OK:
                        self.panel["scene"], self._state_at = name, float("-inf")
                        self.switch.cancel()
            elif await self._send(host, "release") == LOST:
                self._hold["scene"] = now + RETRY_S
            else:
                self.panel["scene"], self._state_at = None, float("-inf")
                self._next_poll = min(self._next_poll, now + 1.0)
                self._hold["switch"] = now + POST_RELEASE_HOLD_S
                self.keeper.mark_released("scene")

        plan = None if self._held("dim", now) else self.keeper.plan("dim", intent.dim, now)
        if plan is not None:
            action, level = plan
            res = await self._send(
                host, "dim", level=level, fade_ms=self.pc.dim_fade_ms,
                for_s=lease if action == "send" else RELEASE_FOR_S,
            )
            if res == LOST:
                self._hold["dim"] = now + RETRY_S
            elif action == "send":
                self.keeper.mark_sent("dim", level, now)
            else:
                self.keeper.mark_released("dim")

    def orientation_preview(
        self,
        show: bool,
        invert_x: bool | None = None,
        invert_y: bool | None = None,
        landscape: bool | None = None,
    ) -> dict[str, Any]:
        now = time.monotonic()
        self._preview.set(show, invert_x, invert_y, self.file.settings["orientation"], now, landscape=landscape)
        self._hold.pop("preview", None)
        self.kick()
        return self._preview.view(now)

    def preview_view(self) -> dict[str, Any]:
        return self._preview.view(time.monotonic())

    async def _lease_preview(self, host: str, now: float) -> None:
        if self._held("preview", now):
            return
        o = self.file.settings["orientation"]
        plan = self._preview.plan(
            (o["invert_x"], o["invert_y"], o.get("landscape", False)),
            self._push_due(), self.push_error, now,
        )
        if plan is None:
            return
        flags, show, for_s = plan
        res = await self._send(
            host, "preview", invert_x=flags[0], invert_y=flags[1], landscape=flags[2],
            show_orientation=show, for_s=for_s,
        )
        if res == LOST:
            self._hold["preview"] = now + RETRY_S
        else:
            self._preview.mark_sent(flags, show, now)

    # ------------------------------------------------------------------ confirmed switching
    async def _drive_switch(self, host: str, now: float) -> None:
        s = self.switch
        self._apply_revert()
        want = self.file.selection
        if (s.busy or want is None or self._want_lease is not None
                or self.keeper.sent.get("scene") is not None or self._held("switch", now)):
            return
        if want == self.panel.get("scene"):
            s.settled(want)
            return
        if NOTIFY_SCENE in (self.panel.get("scene"), self.panel.get("pending")):
            return  # a share-code picture is playing on its own lease: let it run out
        if not s.should_start(want, self.panel.get("scene")):
            return
        names = self.scene_names()
        if names is not None and want not in names:
            self._warn_once(f"unknown selection {want}", "Lumitron has no %r scene: the selection is not played", want)
            return
        if now - self._state_at > SWITCH_FRESH_S:
            t1 = _elapsed_clock()
            ok = await self._poll(host, now)
            now += _elapsed_clock() - t1
            want = self.file.selection
            if (not ok or self.host != host or self.suspended or not self.panel or self._need_resume
                    or s.busy or not s.should_start(want, self.panel.get("scene"))):
                if want == self.panel.get("scene"):
                    s.settled(want)
                return
        s.begin(want, self.panel, now)
        if self._last_seen.get("boot_id") == self.boot_id:
            self._last_seen["switch"] = want  # kept if the panel goes silent (or reboots) in this switch
        self._next_poll = now + sw.SWITCH_POLL_S
        if self.panel.get("pending") == want:
            return
        logger.info("Lumitron switching to %s", want)
        res = await self._send(host, "play", scene=want)
        if not s.busy or s.target != want or res == OK:
            return
        if res == REFUSED:
            self._switch_ended(s.abort(f"{want}: {self.last_error}", sw.REFUSED), now)
        else:
            self._switch_ended(s.abort(f"{want}: link lost", sw.LOST), now)

    def _switch_ended(self, outcome: str, now: float) -> None:
        s = self.switch
        if outcome == sw.DONE:
            logger.info("Lumitron switched to %s", s.target)
        else:
            logger.warning("Lumitron switch failed: %s", s.error)
            self.last_error = f"switch failed: {s.error}"
            if outcome in (sw.LOST, sw.REBOOT):
                self._hold["switch"] = now + RETRY_S
            elif outcome in (sw.SCENE_ERROR, sw.REFUSED):
                rep = self.panel.get("scene")
                if isinstance(rep, str) and rep and rep != s.target and s.target is not None:
                    self._revert = (s.target, rep)
        self.kick()

    def _apply_revert(self) -> None:
        if self._revert is None:
            return
        target, rep = self._revert
        self._revert = None
        if self.file.selection != target or self.keeper.sent.get("scene") is not None:
            return
        try:
            self._write_selection(rep)
            logger.info("Lumitron selection reverted to %s", rep)
        except (ValueError, OSError) as e:
            logger.warning("Lumitron could not revert the selection: %s", e)
