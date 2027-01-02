"""Lumitron transient lease policy and renewal tracking (pure: no I/O, no clock reads)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SCREEN_ACTIVE_STATES = ("starting", "selecting", "streaming")
LOCK_IDLE_PRESENCE = ("away_idle", "locked")
LOCK_ACTIONS = ("nothing", "dim", "blank")
BLANK_SCENE = "blank"


@dataclass(frozen=True)
class Inputs:
    presence: str = "present"
    screen_state: str = "off"
    screen_paused: bool = False
    still_active: bool = False
    away: bool | None = None


@dataclass(frozen=True)
class Intent:
    scene: str | None = None
    dim: float | None = None
    why: str = ""


def screen_active(inp: Inputs) -> bool:
    return inp.screen_state in SCREEN_ACTIVE_STATES and not (
        inp.screen_state == "streaming" and inp.screen_paused
    )


def resolve(
    pc: Any,
    inp: Inputs,
    manual_dim: float | None = None,
    blank_ok: bool = True,
) -> Intent:
    """Resolve transient scene/dim leases (screen mirror, lock/idle, manual dim)."""
    scene: str | None = None
    dim: float | None = None
    why = ""
    if pc.screen_scene and (screen_active(inp) or (inp.still_active and inp.presence not in LOCK_IDLE_PRESENCE)):
        scene = pc.screen_scene
        why = "screen mirror" + ("" if screen_active(inp) else " (held still)")
    elif inp.presence in LOCK_IDLE_PRESENCE:
        action = pc.lock_idle.get("action", "nothing")
        if action == "blank" and blank_ok:
            scene, why = BLANK_SCENE, f"PC {inp.presence}: blank"
        elif action in ("dim", "blank"):
            level = 0.0 if action == "blank" else float(pc.lock_idle.get("level", 0.2))
            dim, why = level, f"PC {inp.presence}: dim {round(level * 100)}%"
    if manual_dim is not None:
        dim = manual_dim
        why = (why + "; " if why else "") + f"manual dim {round(manual_dim * 100)}%"
    return Intent(scene, dim, why)


class LeaseKeeper:
    """Tracks sent leases and decides when to send, renew (every lease_s / 3) or release."""

    def __init__(self, lease_s: float):
        self.lease_s = lease_s
        self.sent: dict[str, tuple[Any, float]] = {}

    @property
    def renew_s(self) -> float:
        return self.lease_s / 3.0

    def reset(self) -> None:
        self.sent.clear()

    def stale(self) -> None:
        """Mark leases due for re-evaluation while remembering them so dropped ones release."""
        self.sent = {k: (v, float("-inf")) for k, (v, _) in self.sent.items()}

    def plan(self, kind: str, want: Any, now: float) -> tuple[str, Any] | None:
        cur = self.sent.get(kind)
        if want is None:
            return ("release", cur[0]) if cur is not None else None
        if cur is None or cur[0] != want or (now - cur[1]) >= self.renew_s:
            return ("send", want)
        return None

    def mark_sent(self, kind: str, value: Any, now: float) -> None:
        self.sent[kind] = (value, now)

    def mark_released(self, kind: str) -> None:
        self.sent.pop(kind, None)


PREVIEW_FOR_S, PREVIEW_RENEW_S, PREVIEW_PUSH_WAIT_S, RELEASE_FOR_S = 30.0, 10.0, 10.0, 0.05


class PreviewLease:
    """Orientation preview lease planner (pure: no I/O, no clock reads)."""

    def __init__(self) -> None:
        self.active: tuple[bool, bool, bool, float] | None = None
        self.end_by = 0.0
        self.sent: tuple[tuple[bool, bool, bool], float] | None = None

    def reset(self) -> None:
        self.sent = None

    def clear(self) -> None:
        self.active = None
        self.end_by = 0.0

    def set(
        self,
        show: bool,
        invert_x: bool | None,
        invert_y: bool | None,
        saved: dict[str, Any],
        now: float,
        landscape: bool | None = None,
    ) -> None:
        if show:
            self.active = (
                bool(saved.get("invert_x", False) if invert_x is None else invert_x),
                bool(saved.get("invert_y", False) if invert_y is None else invert_y),
                bool(saved.get("landscape", False) if landscape is None else landscape),
                now + PREVIEW_FOR_S,
            )
        else:
            self.active = None
            self.end_by = now + PREVIEW_PUSH_WAIT_S

    def view(self, now: float) -> dict[str, Any]:
        if self.active is None or now >= self.active[3]:
            return {"active": False}
        return {"active": True, "invert_x": self.active[0], "invert_y": self.active[1], "landscape": self.active[2]}

    def plan(
        self, saved: tuple[bool, ...], push_due: bool, push_error: str, now: float
    ) -> tuple[tuple[bool, bool, bool], bool, float] | None:
        """Return ``(flags, show_orientation, for_s)`` to send, or None."""
        sv = (bool(saved[0]), bool(saved[1]), bool(saved[2]) if len(saved) > 2 else False)
        if self.active is not None and now >= self.active[3]:
            self.active, self.end_by = None, now + PREVIEW_PUSH_WAIT_S
        if self.active is None:
            if self.sent is None:
                return None
            # Keep preview until the confirmed orientation push lands (avoids flip-back).
            if self.sent[0] == sv and push_due and not push_error and now < self.end_by:
                return None
            return sv, False, RELEASE_FOR_S
        flags = self.active[:3]
        if self.sent is not None and self.sent[0] == flags and now - self.sent[1] < PREVIEW_RENEW_S:
            return None
        return flags, True, PREVIEW_FOR_S

    def mark_sent(self, flags: tuple[bool, ...], show: bool, now: float) -> None:
        f3 = (bool(flags[0]), bool(flags[1]), bool(flags[2]) if len(flags) > 2 else False)
        self.sent = (f3, now) if show else None
