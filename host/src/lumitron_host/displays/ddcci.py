"""DDC/CI monitor backend: brightness (MCCS VCP 0x10) over Linux i2c-dev (stdlib `ddc_enum.I2CTransport`) or
Windows Dxva2 (`monitorcontrol`).

Design (roadmap section 0, "Displays"; design note D2):

- All bus traffic for one monitor goes through ONE `DDCWorker` thread. DDC/CI is slow (tens of ms per transaction,
  some monitors need extra settle time after a set) and blocking, so it never runs on the asyncio loop.
- Writes are coalesced per VCP code: the first set for a code opens a `debounce_ms` window, later sets in the window
  replace its value (last write wins, so a dragged slider writes at most once per window and never starves), and
  every superseded caller's future resolves with the write that finally goes out. A get for a code with a pending
  set flushes that set first, so readers never see a stale value.
- Pacing and retries come from the matched profile's `[ddc]` table (`DDCTiming`).
- `submit_get` / `submit_set` capture `asyncio.get_running_loop()` per call and resolve through
  `loop.call_soon_threadsafe`; nothing binds to a loop at construction (`create_display` runs synchronously).
- The transport is opened lazily on the worker thread at the first job (no bus traffic at startup), and `stop()`
  fails queued futures, then closes it on that thread.
- Not fighting KDE PowerDevil (or any other DDC writer):
  * Policy, `[display] ddc_brightness = "auto" | "on" | "off"`. In `auto` on a KDE session the backend does not
    declare brightness: PowerDevil already drives external monitors over DDC through libddcutil, the KDE dimmer
    (`oslayer/linux/kde.py`) sets normal brightness through PowerDevil and parks with KWin's dimming, so there is
    exactly one DDC writer.
  * Bus arbitration on Linux, always: each transaction holds `flock()` on `/dev/i2c-N`, the lock libddcutil and the
    ddcutil CLI take by default, so packets never interleave (`ddc_enum.I2CTransport`).
  * Value level: `DisplayBrightnessDimmer.restore()` re-reads the monitor and adopts a level someone else set while
    parked instead of overwriting it.
- Capability gating: brightness only. Input (0x60) waits for probing on real hardware; VCP 0xD6 standby is deferred
  (dropped even if a profile declares `[vcp.power]`).
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import re
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .base import Capability, DisplayBase
from .ddc_enum import BusBusy, DDCMonitor, DDCProtocolError, VCPTransport, enumerate_monitors
from .edid import mask_serial
from .profile import DDCTiming, DisplayProfile, EDIDInfo, ProfileError, resolve_profile

if TYPE_CHECKING:
    from ..config import AppConfig

logger = logging.getLogger("lumitron_host.displays.ddcci")

SUPPORTED_CAPS = frozenset({Capability.BRIGHTNESS})
DDC_BRIGHTNESS_MODES = ("auto", "on", "off")


class DDCError(RuntimeError):
    pass


class WorkerStopped(DDCError):
    pass


# --------------------------------------------------------------------------- worker


_Waiter = tuple[asyncio.AbstractEventLoop, asyncio.Future]


@dataclass
class _PendingSet:
    value: int
    due: float
    waiters: list[_Waiter] = field(default_factory=list)


def _resolve(waiter: _Waiter, result: Any = None, exc: BaseException | None = None) -> None:
    loop, fut = waiter

    def apply() -> None:
        if fut.done():  # caller was cancelled / timed out
            return
        if exc is not None:
            fut.set_exception(exc)
        else:
            fut.set_result(result)

    try:
        loop.call_soon_threadsafe(apply)
    except RuntimeError:  # loop closed: nobody is waiting any more
        pass


class DDCWorker:
    """One thread per monitor that serialises, paces and coalesces VCP traffic (see module docstring)."""

    def __init__(
        self,
        opener: Callable[[], VCPTransport],
        timing: DDCTiming,
        *,
        name: str = "ddc",
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._opener = opener
        self._timing = timing
        self._name = name
        self._clock = clock
        self._stop_evt = threading.Event()
        self._sleep = sleep or self._interruptible_sleep
        self._cv = threading.Condition()
        self._sets: dict[int, _PendingSet] = {}
        self._gets: deque[tuple[int, _Waiter, Callable[[int, int], None] | None]] = deque()
        self._stopping = False
        self._thread: threading.Thread | None = None
        self._transport: VCPTransport | None = None
        self._last_tx = float("-inf")
        self._busy_logged = float("-inf")
        self.transactions = 0  # bus transactions actually attempted (tests, diagnostics)

    def _interruptible_sleep(self, seconds: float) -> None:
        """Pacing / retry / settle waits end early on stop(), so stop() is not held up by a retry ladder."""
        if self._stop_evt.wait(max(0.0, seconds)):
            raise WorkerStopped("DDC worker stopped")

    # ---- lifecycle

    def start(self) -> None:
        with self._cv:
            if self._thread is not None or self._stopping:
                return
            self._thread = threading.Thread(target=self._run, name=f"lumitron-{self._name}", daemon=True)
            self._thread.start()

    def stop(self, timeout_s: float = 2.0) -> None:
        with self._cv:
            self._stopping = True
            self._stop_evt.set()
            thread = self._thread
            self._cv.notify_all()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout_s)
            if thread.is_alive():
                logger.warning("DDC worker %s did not stop within %.1fs (bus transaction hung)", self._name, timeout_s)
        self._fail_all(WorkerStopped("DDC worker stopped"))  # also when a hung transaction outlived the join

    # ---- submit (asyncio side)

    async def submit_get(
        self,
        code: int,
        validate: Callable[[int, int], None] | None = None,
    ) -> tuple[int, int]:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        with self._cv:
            if self._stopping:
                raise WorkerStopped("DDC worker stopped")
            self._gets.append((code, (loop, fut), validate))
            self._cv.notify_all()
        self.start()
        return await fut

    async def submit_set(self, code: int, value: int) -> None:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        with self._cv:
            if self._stopping:
                raise WorkerStopped("DDC worker stopped")
            pending = self._sets.get(code)
            if pending is None:
                due = self._clock() + self._timing.debounce_ms / 1000
                self._sets[code] = pending = _PendingSet(value=value, due=due)
            pending.value = value
            pending.waiters.append((loop, fut))
            self._cv.notify_all()
        self.start()
        await fut

    # ---- worker thread

    def _next_job(self) -> tuple[str, int, Any] | None:
        """Under the lock: the next job, or None after waiting (re-check)."""
        if self._gets:
            code, waiter, validate = self._gets[0]
            if code in self._sets:  # flush the pending write first so the read sees it
                return ("set", code, self._sets.pop(code))
            self._gets.popleft()
            return ("get", code, (waiter, validate))
        if self._sets:
            code, pending = min(self._sets.items(), key=lambda kv: kv[1].due)
            wait = pending.due - self._clock()
            if wait <= 0:
                return ("set", code, self._sets.pop(code))
            self._cv.wait(wait)
            return None
        self._cv.wait()
        return None

    def _run(self) -> None:
        try:
            while True:
                with self._cv:
                    if self._stopping:
                        break
                    job = self._next_job()
                if job is None:
                    continue
                kind, code, payload = job
                if kind == "get":
                    waiter, validate = payload

                    def _do_get(t: VCPTransport) -> tuple[int, int]:
                        cur, mx = t.get_vcp(code)
                        if validate is not None:
                            validate(cur, mx)
                        return cur, mx

                    try:
                        _resolve(waiter, self._transact(_do_get))
                    except Exception as e:
                        _resolve(waiter, exc=e)
                else:
                    pending: _PendingSet = payload
                    try:
                        self._transact(lambda t: t.set_vcp(code, pending.value), is_set=True)
                    except Exception as e:
                        for w in pending.waiters:
                            _resolve(w, exc=e)
                    else:
                        for w in pending.waiters:
                            _resolve(w, None)
        finally:
            self._fail_all(WorkerStopped("DDC worker stopped"))
            if self._transport is not None:
                try:
                    self._transport.close()
                finally:
                    self._transport = None

    def _fail_all(self, exc: BaseException) -> None:
        with self._cv:
            gets, sets = list(self._gets), list(self._sets.values())
            self._gets.clear()
            self._sets.clear()
        for _code, w, _validate in gets:
            _resolve(w, exc=exc)
        for p in sets:
            for w in p.waiters:
                _resolve(w, exc=exc)

    def _transact(self, op: Callable[[VCPTransport], Any], *, is_set: bool = False) -> Any:
        t = self._timing
        attempts = 1 + t.retries
        last: Exception | None = None
        for attempt in range(attempts):
            if attempt:
                self._sleep(t.retry_delay_ms / 1000)
            gap = self._last_tx + t.min_interval_ms / 1000 - self._clock()
            if gap > 0:
                self._sleep(gap)
            try:
                if self._transport is None:
                    self._transport = self._opener()
                    set_sleep = getattr(self._transport, "set_sleep", None)
                    if callable(set_sleep):
                        set_sleep(self._sleep)
                self.transactions += 1
                result = op(self._transport)
                self._last_tx = self._clock()
                if is_set and t.ack_delay_ms:
                    self._sleep(t.ack_delay_ms / 1000)
                    self._last_tx = self._clock()
                return result
            except WorkerStopped:
                raise
            except BusBusy as e:
                last = e
                self._last_tx = self._clock()
                if self._clock() - self._busy_logged > 60:
                    self._busy_logged = self._clock()
                    logger.info("DDC %s: bus busy (another DDC client such as PowerDevil); backing off", self._name)
            except Exception as e:
                last = e
                self._last_tx = self._clock()
                if self._transport is not None:
                    # Stale handle (Windows: sleep/resume, mode or HDR change) or unplugged monitor: reopen next time.
                    try:
                        self._transport.close()
                    except Exception:
                        pass
                    self._transport = None
        raise DDCError(f"DDC {self._name}: {last}") from last


# --------------------------------------------------------------------------- display


class DDCCIDisplay(DisplayBase):
    """Generic DDC/CI monitor driven through a `DDCWorker`; capabilities come from the matched profile."""

    name = "ddcci"
    # The daemon wraps its desktop dimmer with `DisplayBrightnessDimmer` for backends that set this.
    drives_desktop_brightness = True

    def __init__(
        self,
        monitor: DDCMonitor,
        profile: DisplayProfile,
        *,
        brightness_enabled: bool = True,
        worker: DDCWorker | None = None,
        **_ignored: Any,
    ) -> None:
        self.monitor = monitor
        self.profile = profile
        caps = profile.capabilities & SUPPORTED_CAPS
        dropped = profile.capabilities - SUPPORTED_CAPS
        if dropped:
            logger.info("DDC profile %r: %s not supported yet (brightness only)", profile.name, sorted(dropped))
        if not brightness_enabled:
            caps -= {Capability.BRIGHTNESS}
        self.capabilities = frozenset(caps)
        label = monitor.edid.connector or monitor.edid.model or "monitor"
        self._worker = worker or DDCWorker(monitor.opener, profile.ddc, name=label)
        self._reported_max: int | None = None

    def _range(self) -> tuple[int, int]:
        b = self.profile.brightness
        assert b is not None
        hi = b.max if b.max is not None else (self._reported_max or 100)
        return b.min, max(hi, b.min + 1)

    def pct_to_raw(self, pct: int) -> int:
        lo, hi = self._range()
        pct = max(0, min(100, int(pct)))
        return lo + round(pct * (hi - lo) / 100)

    def raw_to_pct(self, raw: int) -> int:
        lo, hi = self._range()
        return max(0, min(100, round((raw - lo) * 100 / (hi - lo))))

    async def get_brightness(self) -> int | None:
        if not self.has(Capability.BRIGHTNESS):
            raise self._unsupported(Capability.BRIGHTNESS)
        b = self.profile.brightness
        assert b is not None

        def _validate(cur: int, mx: int) -> None:
            if (cur == 0 and mx == 0) or (mx <= b.min and b.max is None):
                # OLEDs answer (0, 0) while waking or running a pixel refresh: retryable protocol error.
                raise DDCProtocolError(errno.EAGAIN, f"implausible brightness reply (current {cur}, max {mx})")

        cur, mx = await self._worker.submit_get(b.code, validate=_validate)
        if (cur == 0 and mx == 0) or (mx <= b.min and b.max is None):
            raise DDCError(f"DDC: implausible brightness reply (current {cur}, max {mx})")
        if mx > 0:
            self._reported_max = mx
        return self.raw_to_pct(cur)

    async def set_brightness(self, pct: int) -> None:
        if not self.has(Capability.BRIGHTNESS):
            raise self._unsupported(Capability.BRIGHTNESS)
        b = self.profile.brightness
        assert b is not None
        if b.max is None and self._reported_max is None:
            await self.get_brightness()  # learn the monitor's maximum once before scaling
        await self._worker.submit_set(b.code, self.pct_to_raw(pct))

    async def close(self) -> None:
        await asyncio.to_thread(self._worker.stop)

    def describe(self) -> dict[str, Any]:
        e = self.monitor.edid
        return {
            "manufacturer": e.manufacturer,
            "model": e.model,
            "connector": e.connector,
            "serial": mask_serial(e.serial),
            "profile": self.profile.name,
            "profile_draft": self.profile.draft,
        }


# --------------------------------------------------------------------------- selection


SELECTOR_KEYS = ("model", "serial", "mfg", "connector", "bus")


def parse_selector(text: str) -> dict[str, str]:
    """`[display] monitor`: `""` (auto), a bare model glob, or `key=value, ...` with keys `SELECTOR_KEYS`."""
    text = text.strip()
    if not text:
        return {}
    if "=" not in text:
        return {"model": text}
    out: dict[str, str] = {}
    for part in text.split(","):
        if not part.strip():
            continue
        key, sep, value = part.partition("=")
        key = key.strip().lower()
        if not sep or key not in SELECTOR_KEYS:
            raise ValueError(f"[display] monitor: bad selector part {part.strip()!r} (keys: {', '.join(SELECTOR_KEYS)})")
        out[key] = value.strip()
    return out


_DRM_CARD_PREFIX = re.compile(r"^card\d+-")


def _matches(edid: EDIDInfo, sel: dict[str, str]) -> bool:
    import fnmatch

    def glob(have: str, want: str) -> bool:
        return fnmatch.fnmatchcase(have.strip().casefold(), want.strip().casefold())

    bare_connector = _DRM_CARD_PREFIX.sub("", edid.connector)
    checks = {
        "model": lambda v: glob(edid.model, v),
        "serial": lambda v: edid.serial.strip() == v,
        "mfg": lambda v: edid.manufacturer.upper() == v.upper(),
        # "card1-DP-1" (Linux DRM, unique across GPUs) also answers to the bare "DP-1"
        "connector": lambda v: glob(edid.connector, v) or glob(bare_connector, v),
        "bus": lambda v: edid.bus_id == v or edid.bus_id.rsplit("/", 1)[-1] == v,
    }
    return all(checks[k](v) for k, v in sel.items())


def _selector_value(value: str) -> str:
    """Replace selector delimiters (`,` and `=`) with `*` so `parse_selector` always accepts the output."""
    return value.replace(",", "*").replace("=", "*").strip()


def selector_for(edid: EDIDInfo, others: list[EDIDInfo]) -> str:
    """A `[display] monitor` value that picks `edid` out of `others` (for `lumitron displays`). Never contains the
    serial (it is printed masked); identical units on one PC are told apart by connector."""
    sel: dict[str, str] = {}
    if edid.manufacturer:
        sel["mfg"] = _selector_value(edid.manufacturer)
    if edid.model:
        sel["model"] = _selector_value(edid.model)
    if not sel or sum(1 for o in others if _matches(o, sel)) > 1:
        sel["connector"] = _selector_value(edid.connector)
    return ", ".join(f"{k}={v}" for k, v in sel.items())


def select_monitor(monitors: list[DDCMonitor], selector: str, user_dir: Any = None) -> DDCMonitor | None:
    sel = parse_selector(selector)
    if sel:
        hits = [m for m in monitors if _matches(m.edid, sel)]
        if len(hits) > 1:
            logger.warning("[display] monitor %r matches %d monitors; using the first (%s)", selector, len(hits),
                           hits[0].edid.connector)
        return hits[0] if hits else None
    if len(monitors) == 1:
        return monitors[0]
    specific = []
    for m in monitors:
        try:
            if resolve_profile(m.edid, user_dir=user_dir).match.specificity > 0:
                specific.append(m)
        except ProfileError:
            pass
    if len(specific) == 1:
        return specific[0]
    return None


# --------------------------------------------------------------------------- factory


def desktop_owns_ddc(env: dict[str, str] | None = None, platform: str | None = None) -> bool:
    """KDE Plasma's PowerDevil drives external-monitor DDC brightness itself (via libddcutil)."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if not platform.startswith("linux"):
        return False
    # Under `systemd --user` XDG_CURRENT_DESKTOP is imported by Plasma at login; KDE_FULL_SESSION and DESKTOP_SESSION
    # cover sessions that export only those.
    if env.get("KDE_FULL_SESSION", "").lower() == "true":
        return True
    desktops = ":".join(env.get(k, "") for k in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION"))
    return "KDE" in desktops.upper() or "PLASMA" in desktops.upper()


def brightness_enabled(mode: str, *, env: dict[str, str] | None = None, platform: str | None = None) -> bool:
    mode = (mode or "auto").strip().lower()
    if mode == "off":
        return False
    if mode == "on":
        return True
    if mode != "auto":
        logger.warning("Unknown [display] ddc_brightness %r (auto|on|off); using auto", mode)
    return not desktop_owns_ddc(env, platform)


def describe_monitor(m: DDCMonitor) -> str:
    e = m.edid
    serial = mask_serial(e.serial)
    return f"{e.manufacturer} {e.model!r} on {e.connector or '?'} ({e.bus_id or '?'}){' serial ' + serial if serial else ''}"


def create_ddcci_display(cfg: AppConfig, *, monitors: list[DDCMonitor] | None = None) -> DisplayBase:
    """`[display] backend = "ddcci"`. Never raises: anything missing logs and yields a display without caps."""
    from .none import NoneDisplay

    try:
        found = enumerate_monitors() if monitors is None else monitors
    except Exception as e:
        logger.warning("DDC/CI: monitor enumeration failed: %s", e)
        found = []
    if not found:
        logger.warning("[display] backend = \"ddcci\" but no monitor with a DDC/i2c path was found")
        return NoneDisplay()
    try:
        mon = select_monitor(found, cfg.display.monitor)
    except ValueError as e:
        logger.warning("%s", e)
        mon = None
    if mon is None:
        logger.warning(
            "DDC/CI: no monitor selected (set [display] monitor; `lumitron displays` lists them): %s",
            "; ".join(describe_monitor(m) for m in found),
        )
        return NoneDisplay()
    try:
        profile = resolve_profile(mon.edid, cfg.display.profile)
    except (OSError, ProfileError) as e:
        logger.warning("DDC/CI: [display] profile %r: %s; matching by EDID instead", cfg.display.profile, e)
        profile = resolve_profile(mon.edid)
    if profile.draft:
        logger.warning("DDC/CI: profile %r is a draft (not probed on real hardware): %s", profile.name, profile.notes)
    if mon.ambiguous:
        logger.warning("DDC/CI: %s shares a GDI source with another monitor (clone mode); pairing may be wrong",
                       describe_monitor(mon))
    enabled = brightness_enabled(cfg.display.ddc_brightness)
    if not enabled and profile.brightness is not None:
        logger.info(
            "DDC/CI: brightness left to the desktop (KDE PowerDevil drives DDC itself; [display] ddc_brightness=on "
            "overrides)" if desktop_owns_ddc() else "DDC/CI: brightness disabled by [display] ddc_brightness"
        )
    display = DDCCIDisplay(mon, profile, brightness_enabled=enabled)
    logger.info("DDC/CI: %s, profile %r, capabilities %s", describe_monitor(mon), profile.name,
                sorted(display.capabilities))
    return display


# --------------------------------------------------------------------------- `lumitron displays`


def report_lines(cfg: AppConfig, *, monitors: list[DDCMonitor] | None = None, show_serial: bool = False,
                 env: dict[str, str] | None = None, platform: str | None = None) -> list[str]:
    """Human report for `lumitron displays`. Read-only: EDID from sysfs/registry, no VCP traffic."""
    from .ddc_enum import i2c_access
    from .registry import available_backends, resolve_backend_name

    active = resolve_backend_name(cfg)
    lines = [f"Display backend: {active} (configured: {cfg.display.backend or 'auto'}; "
             f"available: {', '.join(available_backends())})"]
    try:
        found = enumerate_monitors() if monitors is None else monitors
    except Exception as e:
        found = []
        lines.append(f"DDC/CI monitor enumeration failed: {e}")
    if not found:
        lines.append("No monitors with a DDC/i2c path found.")
        return lines
    try:
        chosen = select_monitor(found, cfg.display.monitor)
    except ValueError as e:
        chosen = None
        lines.append(str(e))
    edids = [m.edid for m in found]
    lines.append("DDC/CI-capable connections (EDID only; whether the monitor answers DDC/CI is not probed):")
    for m in found:
        e = m.edid
        try:
            prof = resolve_profile(e, cfg.display.profile)
            pname = prof.name + (" [DRAFT]" if prof.draft else "")
        except (OSError, ProfileError) as err:
            pname = f"error: {err}"
        mark = "*" if m is chosen else " "
        serial = e.serial if show_serial else mask_serial(e.serial)
        lines.append(f" {mark} {e.manufacturer} {e.model or '(no name)'}  {e.connector}  {e.bus_id}")
        lines.append(f"     product 0x{(e.product_code or 0):04X}  serial {serial or '-'}  profile: {pname}")
        hint = i2c_access(e.bus_id)
        if hint:
            lines.append(f"     i2c: {hint}")
        if m.ambiguous:
            lines.append("     note: clone mode, pairing with the physical monitor may be wrong")
        lines.append(f'     [display] monitor = "{selector_for(e, edids)}"')
    if active == "ddcci":
        mode = cfg.display.ddc_brightness
        if brightness_enabled(mode, env=env, platform=platform):
            lines.append(f"DDC brightness: driven by lumitron (ddc_brightness = {mode!r}).")
        elif desktop_owns_ddc(env, platform) and mode == "auto":
            lines.append("DDC brightness: left to KDE PowerDevil (ddc_brightness = 'auto' on Plasma); "
                         "set ddc_brightness = \"on\" to drive it from lumitron.")
        else:
            lines.append(f"DDC brightness: off (ddc_brightness = {mode!r}).")
        if chosen is None:
            lines.append("No monitor selected: set [display] monitor to one of the lines above.")
    else:
        lines.append('To use one: [display] backend = "ddcci" in config.toml.')
    return lines
