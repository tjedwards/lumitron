"""Windows aggregate system telemetry (ctypes only, no WMI/PowerShell/psutil).

Win32 is reached only through ``win32.api()``, so this module imports cleanly on Linux for tests.
"""

from __future__ import annotations

import ctypes
import logging
import time
from collections.abc import Callable

from ..base import SystemTelemetry, TelemetrySample
from . import win32

logger = logging.getLogger("lumitron_host.oslayer.windows.telemetry")


def _filetime_int(ft: win32.FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


class WindowsSystemTelemetry(SystemTelemetry):
    """Reads aggregate CPU, network and memory stats via Win32 ``kernel32`` and ``iphlpapi``."""

    supported = True

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._prev_cpu: tuple[int, int] | None = None
        self._prev_net: tuple[float, int, int] | None = None

    def reset(self) -> None:
        self._prev_cpu = None
        self._prev_net = None

    def sample(self) -> TelemetrySample:
        now = self._clock()
        rx_bps, tx_bps = self._sample_net(now)
        return TelemetrySample(
            cpu=self._sample_cpu(),
            temp_c=None,
            rx_bytes_per_s=rx_bps,
            tx_bytes_per_s=tx_bps,
            mem=self._sample_mem(),
        )

    def _sample_cpu(self) -> float:
        try:
            a = win32.api()
        except OSError:
            return 0.0
        idle = win32.FILETIME()
        kernel = win32.FILETIME()
        user = win32.FILETIME()
        if not a.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return 0.0
        idle_t = _filetime_int(idle)
        # GetSystemTimes kernel time includes idle time.
        total = _filetime_int(kernel) + _filetime_int(user)
        prev = self._prev_cpu
        self._prev_cpu = (total, idle_t)
        if prev is None:
            return 0.0
        d_total = total - prev[0]
        d_idle = idle_t - prev[1]
        if d_total <= 0:
            return 0.0
        return max(0.0, min(1.0, (d_total - d_idle) / d_total))

    def _sample_net(self, now: float) -> tuple[float, float]:
        try:
            a = win32.api()
        except OSError:
            return 0.0, 0.0
        table_ptr = ctypes.c_void_p()
        rc = a.iphlpapi.GetIfTable2(ctypes.byref(table_ptr))
        if rc != win32.NO_ERROR or not table_ptr.value:
            return 0.0, 0.0
        total_rx = 0
        total_tx = 0
        try:
            tbl = win32.MIB_IF_TABLE2.from_address(table_ptr.value)
            base = table_ptr.value + win32.MIB_IF_TABLE2.Table.offset
            row_size = ctypes.sizeof(win32.MIB_IF_ROW2)
            for i in range(tbl.NumEntries):
                row = win32.MIB_IF_ROW2.from_address(base + i * row_size)
                if row.OperStatus == win32.IF_OPER_STATUS_UP and row.Type != win32.IF_TYPE_SOFTWARE_LOOPBACK:
                    total_rx += int(row.InOctets)
                    total_tx += int(row.OutOctets)
        finally:
            a.iphlpapi.FreeMibTable(table_ptr)

        prev = self._prev_net
        self._prev_net = (now, total_rx, total_tx)
        if prev is None:
            return 0.0, 0.0
        dt = now - prev[0]
        if dt <= 0:
            return 0.0, 0.0
        return max(0.0, (total_rx - prev[1]) / dt), max(0.0, (total_tx - prev[2]) / dt)

    def _sample_mem(self) -> float | None:
        try:
            a = win32.api()
        except OSError:
            return None
        ms = win32.MEMORYSTATUSEX(dwLength=ctypes.sizeof(win32.MEMORYSTATUSEX))
        if not a.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
            return None
        return max(0.0, min(1.0, int(ms.dwMemoryLoad) / 100.0))
