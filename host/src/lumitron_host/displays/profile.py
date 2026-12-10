"""Monitor profile TOML format for the DDC/CI backend (format and parser only; used from wave D).

A profile describes one monitor MODEL's quirks. Which physical monitor to drive on this PC is per-machine config
(`[display] monitor`), not part of a profile.

```toml
schema = 1
name = "Generic DDC/CI"

[match]                     # EDID identity; every key given must match, absent keys are wildcards
manufacturer = "HPN"        # 3-letter PNP id (case-insensitive)
model = "OMEN 27qs"         # monitor-name descriptor (0xFC); compared case-folded, spaces trimmed;
                            # a trailing "*" makes it a prefix match (EDID names are cut at 13 chars)
product_code = 0x1234       # optional

[ddc]
min_interval_ms = 50        # spacing between bus transactions
ack_delay_ms = 0            # extra wait after a set (slow-ack monitors)
retries = 2
retry_delay_ms = 100        # wait before a retry (don't hit the same NACK immediately)
debounce_ms = 150           # coalesce slider spam: last write per VCP code wins

[capabilities]              # optional overrides; absent = derived from the [vcp.*] tables present
standby = false             # 0xD6 is deferred (roadmap section 0)

[vcp.brightness]
code = 0x10
min = 0                     # optional; default 0
max = 100                   # optional; default = the maximum the monitor reports

[vcp.input]
code = 0x60
mask = 0xFF                 # optional; many monitors set vendor flags in the high byte
values = { HDMI_1 = 0x11, DP_1 = 0x0F }

[vcp.power]
code = 0xD6
on = 0x01
standby = 0x04

[vcp.extra]                 # vendor / OLED-care codes, name -> code; documented, not wired to the UI
```

Lookup order (first match wins): `[display] profile` (explicit name or path) > user profiles in
`~/.config/lumitron/displays/*.toml` > shipped `lumitron_host/displays/profiles/*.toml`. Within one directory the
profile whose `[match]` names more keys wins; a profile with an empty `[match]` is the generic fallback.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from .base import Capability

SCHEMA_VERSION = 1


class ProfileError(ValueError):
    """A profile file is malformed."""


@dataclass(frozen=True)
class EDIDInfo:
    """What a monitor says about itself (EDID), plus where it is attached."""

    manufacturer: str = ""  # PNP id, e.g. "HPN"
    product_code: int | None = None
    model: str = ""  # monitor-name descriptor
    serial: str = ""
    connector: str = ""  # e.g. "DP-1" (Linux DRM) or a Windows display path
    bus_id: str = ""  # e.g. "/dev/i2c-5"; opaque on Windows


@dataclass(frozen=True)
class ProfileMatch:
    manufacturer: str = ""
    model: str = ""
    product_code: int | None = None

    @property
    def specificity(self) -> int:
        model = self.model.strip().rstrip("*")  # a bare "*" is a wildcard, not a constraint
        return sum(1 for v in (self.manufacturer.strip(), model, self.product_code) if v not in ("", None))

    def matches(self, edid: EDIDInfo) -> bool:
        if self.manufacturer.strip() and self.manufacturer.strip().upper() != edid.manufacturer.strip().upper():
            return False
        if self.product_code is not None and self.product_code != edid.product_code:
            return False
        if self.model:
            want = self.model.strip().casefold()
            have = edid.model.strip().casefold()
            if want.endswith("*"):
                if not have.startswith(want[:-1]):
                    return False
            elif want != have:
                return False
        return True


@dataclass(frozen=True)
class DDCTiming:
    min_interval_ms: int = 50
    ack_delay_ms: int = 0
    retries: int = 2
    retry_delay_ms: int = 100
    debounce_ms: int = 150


@dataclass(frozen=True)
class VCPRange:
    code: int
    min: int = 0
    max: int | None = None  # None = use the maximum the monitor reports


@dataclass(frozen=True)
class VCPInput:
    code: int = 0x60
    mask: int | None = None
    values: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class VCPPower:
    code: int = 0xD6
    on: int = 0x01
    standby: int = 0x04


@dataclass(frozen=True)
class DisplayProfile:
    name: str
    match: ProfileMatch = field(default_factory=ProfileMatch)
    ddc: DDCTiming = field(default_factory=DDCTiming)
    brightness: VCPRange | None = None
    input: VCPInput | None = None
    power: VCPPower | None = None
    extra: dict[str, int] = field(default_factory=dict)
    overrides: dict[Capability, bool] = field(default_factory=dict)

    @property
    def capabilities(self) -> frozenset[Capability]:
        caps: set[Capability] = set()
        if self.brightness is not None:
            caps.add(Capability.BRIGHTNESS)
        if self.input is not None:
            caps.update((Capability.INPUT_READ, Capability.INPUT_SWITCH))
        if self.power is not None:
            caps.add(Capability.STANDBY)
        for cap, on in self.overrides.items():
            (caps.add if on else caps.discard)(cap)
        return frozenset(caps)


def _int(v: Any, where: str, lo: int = 0, hi: int = 0xFFFF) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ProfileError(f"{where}: expected an integer, got {v!r}")
    if not lo <= v <= hi:
        raise ProfileError(f"{where}: {v} out of range {lo}..{hi}")
    return v


def _str(v: Any, where: str) -> str:
    if not isinstance(v, str):
        raise ProfileError(f"{where}: expected a string, got {v!r}")
    return v.strip()


# Capabilities a DDC/CI profile can switch on, and the [vcp.*] table each one needs.
_DDC_CAPABILITY_TABLES: dict[Capability, str] = {
    Capability.BRIGHTNESS: "brightness",
    Capability.INPUT_READ: "input",
    Capability.INPUT_SWITCH: "input",
    Capability.STANDBY: "power",
}
_DDC_TIMING_LIMITS = {"retries": 10}  # others are milliseconds, 0..60000


def _table(raw: dict[str, Any], key: str, where: str) -> dict[str, Any] | None:
    v = raw.get(key)
    if v is None:
        return None
    if not isinstance(v, dict):
        raise ProfileError(f"{where}{key}: expected a table")
    return v


def parse_profile(raw: dict[str, Any]) -> DisplayProfile:
    schema = raw.get("schema", SCHEMA_VERSION)
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != SCHEMA_VERSION:
        raise ProfileError(f"unsupported profile schema {schema!r} (expected {SCHEMA_VERSION})")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ProfileError("profile needs a non-empty `name`")

    m = _table(raw, "match", "") or {}
    pc = m.get("product_code")
    match = ProfileMatch(
        manufacturer=_str(m.get("manufacturer", ""), "match.manufacturer"),
        model=_str(m.get("model", ""), "match.model"),
        product_code=None if pc is None else _int(pc, "match.product_code"),
    )

    d = _table(raw, "ddc", "") or {}
    defaults = DDCTiming()
    ddc = DDCTiming(**{
        k: _int(d.get(k, getattr(defaults, k)), f"ddc.{k}", 0, _DDC_TIMING_LIMITS.get(k, 60_000))
        for k in ("min_interval_ms", "ack_delay_ms", "retries", "retry_delay_ms", "debounce_ms")
    })

    vcp = _table(raw, "vcp", "") or {}
    brightness = power = None
    inp = None
    if (b := _table(vcp, "brightness", "vcp.")) is not None:
        mx = b.get("max")
        brightness = VCPRange(
            code=_int(b.get("code", 0x10), "vcp.brightness.code", 0, 0xFF),
            min=_int(b.get("min", 0), "vcp.brightness.min"),
            max=None if mx is None else _int(mx, "vcp.brightness.max"),
        )
        if brightness.max is not None and brightness.min >= brightness.max:
            raise ProfileError("vcp.brightness: min must be below max")
    if (i := _table(vcp, "input", "vcp.")) is not None:
        values = i.get("values", {})
        if not isinstance(values, dict):
            raise ProfileError("vcp.input.values: expected a table")
        mask = i.get("mask")
        inp = VCPInput(
            code=_int(i.get("code", 0x60), "vcp.input.code", 0, 0xFF),
            mask=None if mask is None else _int(mask, "vcp.input.mask"),
            values={str(k): _int(v, f"vcp.input.values.{k}") for k, v in values.items()},
        )
    if (p := _table(vcp, "power", "vcp.")) is not None:
        power = VCPPower(
            code=_int(p.get("code", 0xD6), "vcp.power.code", 0, 0xFF),
            on=_int(p.get("on", 0x01), "vcp.power.on"),
            standby=_int(p.get("standby", 0x04), "vcp.power.standby"),
        )
    extra_raw = _table(vcp, "extra", "vcp.") or {}
    extra = {str(k): _int(v, f"vcp.extra.{k}", 0, 0xFF) for k, v in extra_raw.items()}

    caps_raw = _table(raw, "capabilities", "") or {}
    overrides: dict[Capability, bool] = {}
    for k, v in caps_raw.items():
        try:
            cap = Capability(k)
        except ValueError:
            raise ProfileError(f"capabilities.{k}: unknown capability") from None
        if not isinstance(v, bool):
            raise ProfileError(f"capabilities.{k}: expected true/false")
        if v:
            table = _DDC_CAPABILITY_TABLES.get(cap)
            if table is None:
                raise ProfileError(f"capabilities.{k}: not something DDC/CI can do")
            if _table(vcp, table, "vcp.") is None:
                raise ProfileError(f"capabilities.{k} = true needs a [vcp.{table}] table")
        overrides[cap] = v

    return DisplayProfile(
        name=name.strip(),
        match=match,
        ddc=ddc,
        brightness=brightness,
        input=inp,
        power=power,
        extra=extra,
        overrides=overrides,
    )


def load_profile(path: Path) -> DisplayProfile:
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ProfileError(f"{path}: {e}") from e
    try:
        return parse_profile(raw)
    except ProfileError as e:
        raise ProfileError(f"{path}: {e}") from e


def shipped_profiles() -> list[DisplayProfile]:
    """Profiles bundled with the package (`displays/profiles/*.toml`), via importlib.resources."""
    out: list[DisplayProfile] = []
    root = resources.files(__package__) / "profiles"
    if not root.is_dir():
        return out
    for entry in sorted(root.iterdir(), key=lambda e: e.name):
        if entry.name.endswith(".toml"):
            out.append(parse_profile(tomllib.loads(entry.read_text(encoding="utf-8"))))
    return out


def best_match(profiles: list[DisplayProfile], edid: EDIDInfo) -> DisplayProfile | None:
    """Most specific matching profile in one directory (ties: first in order)."""
    best: DisplayProfile | None = None
    for prof in profiles:
        if prof.match.matches(edid) and (best is None or prof.match.specificity > best.match.specificity):
            best = prof
    return best
