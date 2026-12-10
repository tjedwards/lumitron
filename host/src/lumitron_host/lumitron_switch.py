"""Confirmed scene switching (pure: no I/O, no clock reads): one switch in flight, last click wins."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SWITCH_POLL_S = 0.15
# ~2x headroom over slow parallax scenes on the board (4.0-4.3 s with .py, ~3.2 s with .mpy).
SWITCH_TIMEOUT_S = 8.0
MAX_AUTO_RETRIES = 2

IDLE, SWITCHING, FAILED = "idle", "switching", "failed"
DONE, SCENE_ERROR, REFUSED, TIMEOUT, REBOOT, LOST = (
    "done", "scene_error", "refused", "timeout", "reboot", "lost",
)


def _advanced(seq: Any, before: Any) -> bool:
    if not isinstance(seq, int) or isinstance(seq, bool):
        return False
    if not isinstance(before, int) or isinstance(before, bool):
        return True
    return seq > before


@dataclass
class Switcher:
    status: str = IDLE
    target: str | None = None
    error: str = ""
    started: float = 0.0
    seq_before: Any = None
    err_before: Any = None
    boot_before: Any = None
    legacy: bool = False          # firmware without scene_seq: confirm on scene == target
    suppressed: str | None = None
    retries: int = 0

    @property
    def busy(self) -> bool:
        return self.status == SWITCHING

    def view(self) -> dict[str, Any]:
        return {"status": self.status, "target": self.target, "error": self.error or None}

    def should_start(self, desired: str | None, reported: Any) -> bool:
        return (
            not self.busy
            and isinstance(desired, str)
            and desired != reported
            and desired != self.suppressed
        )

    def begin(self, target: str, st: dict[str, Any], now: float) -> None:
        if target != self.target:
            self.retries = 0
        self.status, self.target, self.error, self.started = SWITCHING, target, "", now
        self.seq_before = st.get("scene_seq")
        self.legacy = "scene_seq" not in st
        self.err_before = st.get("scene_error")
        self.boot_before = st.get("boot_id")

    def check(self, st: dict[str, Any], now: float) -> str | None:
        if not self.busy:
            return None
        if st.get("boot_id") != self.boot_before:
            return self.abort("the panel rebooted mid-switch", REBOOT)
        scene = st.get("scene")
        if scene == self.target and (self.legacy or _advanced(st.get("scene_seq"), self.seq_before)):
            return self._done()
        err = st.get("scene_error")
        if err and self._fails_target(err, st, scene):
            text = err.get("error") or err if isinstance(err, dict) else err
            return self.abort(f"{self.target}: {text}", SCENE_ERROR)
        if now - self.started >= SWITCH_TIMEOUT_S:
            return self.abort(f"{self.target}: no confirmation within {SWITCH_TIMEOUT_S:.0f} s", TIMEOUT)
        return None

    def _fails_target(self, err: Any, st: dict[str, Any], scene: Any) -> bool:
        """Ignore stale scene_error for other scenes; catch both new errors and repeat clicks."""
        named = err.get("scene") if isinstance(err, dict) else None
        if named is not None and named != self.target:
            return False
        if err != self.err_before:
            return True
        return not self.legacy and "pending" in st and st["pending"] is None and scene != self.target

    def abort(self, why: str, kind: str, count: bool = True) -> str:
        if not self.busy:
            return kind
        self.status, self.error = FAILED, why
        if kind in (REBOOT, LOST):
            self.retries += 1 if count else 0
            if self.retries >= MAX_AUTO_RETRIES:
                self.suppressed = self.target
        else:
            self.suppressed = self.target
        return kind

    def cancel(self) -> None:
        if self.busy:
            self.status, self.error = IDLE, ""

    def _done(self) -> str:
        self.status, self.error, self.retries = IDLE, "", 0
        if self.suppressed == self.target:
            self.suppressed = None
        return DONE

    def settled(self, scene: Any) -> None:
        if self.suppressed == scene:
            self.suppressed = None
        if self.status == FAILED and self.target == scene:
            self.status, self.error = IDLE, ""

    def user_select(self) -> None:
        self.suppressed = None
        self.retries = 0
        if self.status == FAILED:
            self.status, self.error = IDLE, ""
