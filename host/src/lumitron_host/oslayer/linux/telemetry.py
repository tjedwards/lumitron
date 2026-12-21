"""Linux aggregate system telemetry (stdlib only, no subprocesses)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path

from ..base import SystemTelemetry, TelemetrySample

logger = logging.getLogger("lumitron_host.oslayer.linux.telemetry")

_HWMON_DRIVERS = ("k10temp", "zenpower", "coretemp")
_HWMON_LABELS = ("Tctl", "Tdie", "Package id 0")
_EXCLUDED_NET_PREFIXES = ("veth", "docker", "br-", "virbr")


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None


def _is_excluded_iface(name: str) -> bool:
    return name == "lo" or name.startswith(_EXCLUDED_NET_PREFIXES)


def _pick_hwmon_input(hwmon_dir: Path) -> Path | None:
    """Choose Tctl / Tdie / Package id 0 inside ``hwmon_dir``, else ``temp1_input``."""
    by_label: dict[str, Path] = {}
    for label_path in sorted(hwmon_dir.glob("temp*_label")):
        label = (_read_text(label_path) or "").strip()
        if label not in _HWMON_LABELS or label in by_label:
            continue
        input_path = label_path.with_name(label_path.name[:-6] + "_input")
        if input_path.is_file():
            by_label[label] = input_path
    for preferred in _HWMON_LABELS:
        if preferred in by_label:
            return by_label[preferred]
    fallback = hwmon_dir / "temp1_input"
    return fallback if fallback.is_file() else None


class LinuxSystemTelemetry(SystemTelemetry):
    """Reads aggregate CPU, temperature, network and memory stats from ``/proc`` and ``/sys``."""

    supported = True

    def __init__(
        self,
        proc_root: Path | str = Path("/proc"),
        sys_root: Path | str = Path("/sys"),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._proc = Path(proc_root)
        self._sys = Path(sys_root)
        self._clock = clock
        self._prev_cpu: tuple[int, int] | None = None
        self._prev_net: tuple[float, int, int] | None = None
        self._temp_scanned = False
        self._temp_path: Path | None = None

    def reset(self) -> None:
        self._prev_cpu = None
        self._prev_net = None

    def sample(self) -> TelemetrySample:
        now = self._clock()
        rx_bps, tx_bps = self._sample_net(now)
        return TelemetrySample(
            cpu=self._sample_cpu(),
            temp_c=self._sample_temp(),
            rx_bytes_per_s=rx_bps,
            tx_bytes_per_s=tx_bps,
            mem=self._sample_mem(),
        )

    def _sample_cpu(self) -> float:
        text = _read_text(self._proc / "stat")
        if not text:
            return 0.0
        first = text.splitlines()[0]
        parts = first.split()
        if len(parts) < 5 or parts[0] != "cpu":
            return 0.0
        try:
            # First 8 columns: user, nice, system, idle, iowait, irq, softirq, steal
            # (guest / guest_nice are already included in user / nice).
            vals = [int(x) for x in parts[1:9]]
        except ValueError:
            return 0.0
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals)
        prev = self._prev_cpu
        self._prev_cpu = (total, idle)
        if prev is None:
            return 0.0
        d_total = total - prev[0]
        d_idle = idle - prev[1]
        if d_total <= 0:
            return 0.0
        return max(0.0, min(1.0, (d_total - d_idle) / d_total))

    def _find_temp_path(self) -> Path | None:
        hwmon_root = self._sys / "class" / "hwmon"
        by_driver: dict[str, Path] = {}
        try:
            hwmon_dirs = sorted(hwmon_root.glob("hwmon*"))
        except OSError:
            hwmon_dirs = []
        for d in hwmon_dirs:
            name = (_read_text(d / "name") or "").strip()
            if name in _HWMON_DRIVERS and name not in by_driver:
                candidate = _pick_hwmon_input(d)
                if candidate is not None:
                    by_driver[name] = candidate
        for driver in _HWMON_DRIVERS:
            if driver in by_driver:
                return by_driver[driver]

        thermal_root = self._sys / "class" / "thermal"
        try:
            tz_dirs = sorted(thermal_root.glob("thermal_zone*"))
        except OSError:
            tz_dirs = []
        for tz in tz_dirs:
            if (_read_text(tz / "type") or "").strip() == "x86_pkg_temp":
                temp_file = tz / "temp"
                if temp_file.is_file():
                    return temp_file
        return None

    def _sample_temp(self) -> float | None:
        if not self._temp_scanned:
            self._temp_scanned = True
            self._temp_path = self._find_temp_path()
        if self._temp_path is None:
            return None
        raw = _read_text(self._temp_path)
        if raw is None:
            return None
        try:
            return int(raw.strip()) / 1000.0
        except ValueError:
            return None

    def _sample_net(self, now: float) -> tuple[float, float]:
        text = _read_text(self._proc / "net" / "dev")
        if not text:
            return 0.0, 0.0
        total_rx = 0
        total_tx = 0
        for line in text.splitlines():
            if ":" not in line:
                continue
            iface, rest = line.split(":", 1)
            iface = iface.strip()
            if not iface or _is_excluded_iface(iface):
                continue
            cols = rest.split()
            if len(cols) < 9:
                continue
            try:
                total_rx += int(cols[0])
                total_tx += int(cols[8])
            except ValueError:
                continue
        prev = self._prev_net
        self._prev_net = (now, total_rx, total_tx)
        if prev is None:
            return 0.0, 0.0
        dt = now - prev[0]
        if dt <= 0:
            return 0.0, 0.0
        return max(0.0, (total_rx - prev[1]) / dt), max(0.0, (total_tx - prev[2]) / dt)

    def _sample_mem(self) -> float | None:
        text = _read_text(self._proc / "meminfo")
        if not text:
            return None
        vals: dict[str, int] = {}
        for line in text.splitlines():
            if ":" not in line:
                continue
            key, rest = line.split(":", 1)
            if key not in ("MemTotal", "MemAvailable"):
                continue
            parts = rest.split()
            if not parts:
                continue
            try:
                vals[key] = int(parts[0])
            except ValueError:
                continue
            if len(vals) == 2:
                break
        total = vals.get("MemTotal")
        avail = vals.get("MemAvailable")
        if total is None or avail is None or total <= 0:
            return None
        return max(0.0, min(1.0, (total - avail) / total))
