"""Find DDC/CI-capable monitors with their EDID identity, and open a VCP transport for one.

Enumeration is read-only: it reads EDID (sysfs on Linux, the registry on Windows) and never talks VCP. Opening a
transport is deferred to an *opener* callable that the `DDCWorker` runs on its own thread, so i2c fds (Linux) and
physical-monitor handles (Windows, `DestroyPhysicalMonitor` has thread affinity) live and die on that thread.

`monitorcontrol` is imported lazily, only when a transport is opened; enumeration needs only the standard library.

Linux
    `/sys/class/drm/card*-<connector>/` with `status` == connected and a non-empty `edid`; the `ddc` symlink names
    the i2c adapter (`i2c-N` -> `/dev/i2c-N`). Needs read/write access to `/dev/i2c-N` (group `i2c` and the
    `i2c-dev` module, see README) only when the transport opens.

Windows
    `QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS)` gives each active path's GDI source name (`\\\\.\\DISPLAYn`) and
    target `monitorDevicePath` (`\\\\?\\DISPLAY#HPN3699#5&...&UID4352#{guid}`); the full EDID is read from
    `HKLM\\SYSTEM\\CurrentControlSet\\Enum\\DISPLAY\\<hwid>\\<instance>\\Device Parameters\\EDID`. Physical monitor
    handles come from `EnumDisplayMonitors` -> `GetMonitorInfoW` (same GDI name) -> `GetPhysicalMonitorsFromHMONITOR`;
    targets and physical monitors sharing one GDI source (clone mode) are paired by order, which Windows does not
    guarantee, so such monitors are flagged `ambiguous`. No WMI: the registry already holds the whole EDID.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .edid import EDIDError, parse_edid, pnp_id
from .profile import EDIDInfo

logger = logging.getLogger("lumitron_host.displays.ddcci")

DRM_ROOT = Path("/sys/class/drm")


class VCPTransport(Protocol):
    """Blocking access to one monitor's VCP codes. Opened, used and closed only on its `DDCWorker` thread."""

    def get_vcp(self, code: int) -> tuple[int, int]:
        """Return (current, maximum)."""
        ...

    def set_vcp(self, code: int, value: int) -> None: ...

    def close(self) -> None: ...


class BusBusy(OSError):
    """Another process (PowerDevil/libddcutil, ddcutil CLI) holds the bus lock."""


def i2c_access(bus_id: str) -> str:
    """'' if the i2c device is usable, else a short hint (for `lumitron displays`)."""
    if not bus_id.startswith("/dev/"):
        return ""
    if not os.path.exists(bus_id):
        return "missing (load the i2c-dev module)"
    if not os.access(bus_id, os.R_OK | os.W_OK):
        return "no permission (add yourself to the i2c group / install the udev rule, see README)"
    return ""


@dataclass(frozen=True)
class DDCMonitor:
    edid: EDIDInfo
    opener: Callable[[], VCPTransport] = field(compare=False, repr=False)
    ambiguous: bool = False  # Windows clone-mode pairing by order; see module docstring


# --------------------------------------------------------------------------- transports


def _import_monitorcontrol_vcp() -> Any:
    try:
        from monitorcontrol import vcp  # type: ignore[import-not-found]
    except ImportError as e:
        raise RuntimeError(
            "DDC/CI on Windows needs the 'monitorcontrol' package (a dependency of lumitron on Windows; reinstall)"
        ) from e
    return vcp


_NO_HANDLE = object()


class MonitorControlTransport:
    """Windows: `VCPTransport` over a `monitorcontrol` VCP object (entered on creation, exited on close).

    Destroys the physical monitor handle deterministically in `close()` on the calling (worker) thread instead of
    relying on `WindowsVCP.__del__`, and drops its reference to the VCP object.
    """

    def __init__(
        self,
        vcp_obj: Any,
        *,
        handle: Any = _NO_HANDLE,
        destroy: Callable[[Any], None] | None = None,
    ) -> None:
        self._vcp: Any = vcp_obj
        self._handle: Any = getattr(vcp_obj, "handle", _NO_HANDLE) if handle is _NO_HANDLE else handle
        self._destroy: Callable[[Any], None] = _destroy_physical_handle if destroy is None else destroy
        self._vcp.__enter__()

    def get_vcp(self, code: int) -> tuple[int, int]:
        cur, mx = self._vcp.get_vcp_feature(code)
        return int(cur), int(mx)

    def set_vcp(self, code: int, value: int) -> None:
        self._vcp.set_vcp_feature(code, value)

    def close(self) -> None:
        vcp, self._vcp = self._vcp, None
        handle, self._handle = self._handle, _NO_HANDLE
        if vcp is not None:
            try:
                vcp.__exit__(None, None, None)
            except Exception as e:  # closing must not mask the reason we're closing
                logger.debug("DDC transport close failed: %s", e)
        if handle is not _NO_HANDLE:
            try:
                self._destroy(handle)
            except Exception as e:
                logger.debug("DDC physical monitor destroy failed: %s", e)


class DDCProtocolError(OSError):
    """Malformed, null or negative DDC/CI reply (retryable: monitors NACK while busy, waking or refreshing pixels)."""


I2C_SLAVE = 0x0703
DDC_ADDR = 0x37  # DDC/CI slave (7-bit); 0x6E/0x6F on the wire
HOST_ADDR = 0x51  # source address byte of host -> display packets
REPLY_CHECKSUM_SEED = 0x50  # display -> host checksums start from the virtual host address 0x50


def _xor(data: bytes | bytearray, seed: int) -> int:
    for b in data:
        seed ^= b
    return seed


def build_get_request(code: int) -> bytes:
    body = bytes((HOST_ADDR, 0x82, 0x01, code))
    return body + bytes((_xor(body, DDC_ADDR << 1),))


def build_set_request(code: int, value: int) -> bytes:
    body = bytes((HOST_ADDR, 0x84, 0x03, code, (value >> 8) & 0xFF, value & 0xFF))
    return body + bytes((_xor(body, DDC_ADDR << 1),))


def parse_get_reply(reply: bytes, code: int) -> tuple[int, int]:
    """11-byte VCP feature reply -> (current, maximum). Raises `DDCProtocolError` on anything else."""
    if len(reply) < 3:
        raise DDCProtocolError(errno.EIO, f"short DDC reply ({len(reply)} bytes)")
    length = reply[1] & 0x7F
    if length == 0:
        raise DDCProtocolError(errno.EAGAIN, "DDC null reply (monitor busy or code unsupported)")
    if len(reply) < 11 or length != 8:
        raise DDCProtocolError(errno.EIO, f"unexpected DDC reply length {length}")
    payload, checksum = reply[:10], reply[10]
    # The spec seeds the reply checksum with 0x50; some scalers seed with nothing. Accept both, reject the rest.
    if checksum not in (_xor(payload, REPLY_CHECKSUM_SEED), _xor(payload, 0)):
        raise DDCProtocolError(errno.EIO, "DDC reply checksum mismatch")
    if reply[2] != 0x02:
        raise DDCProtocolError(errno.EIO, f"unexpected DDC reply opcode 0x{reply[2]:02X}")
    if reply[3] != 0x00:
        raise DDCProtocolError(errno.EOPNOTSUPP, f"monitor reports VCP 0x{code:02X} unsupported")
    if reply[4] != code:
        raise DDCProtocolError(errno.EIO, f"DDC reply for VCP 0x{reply[4]:02X}, asked 0x{code:02X}")
    maximum = (reply[6] << 8) | reply[7]
    current = (reply[8] << 8) | reply[9]
    return current, maximum


class I2CTransport:
    """Linux: DDC/CI over `/dev/i2c-N` with the standard library, one open+flock per transaction.

    Each transaction opens the device, takes `flock(LOCK_EX)`, sets the slave address, does write (+ 40 ms + read)
    or write (+ 50 ms settle), and releases the lock and closes the fd. libddcutil/ddcutil >= 2.1 lock `/dev/i2c-N`
    the same way by default (`--enable-flock`), so lumitron, KDE PowerDevil and the ddcutil CLI never interleave
    packets on one bus. Opening per transaction also survives the device node being recreated (hotplug, dock, GPU
    reset), where a long-lived fd would lock a dead inode. A busy lock is polled for `lock_wait_s`, then raises
    `BusBusy` (the worker's retry policy applies; between retries the lock is released).

    Not `monitorcontrol.LinuxVCP`: it probes the bus in `__enter__` before a lock could be taken, splits each read
    into two i2c transactions, and ignores reply checksums by default.
    """

    REPLY_DELAY_S = 0.04  # DDC/CI: host waits >= 40 ms between request and reading the reply
    SET_SETTLE_S = 0.05  # DDC/CI: >= 50 ms after a set before the next message

    def __init__(
        self,
        bus_number: int,
        lock_wait_s: float = 1.0,
        *,
        os_mod: Any = os,
        fcntl_mod: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if fcntl_mod is None:
            import fcntl as fcntl_mod  # noqa: PLC0415 - Linux only
        self.path = f"/dev/i2c-{bus_number}"
        self._os = os_mod
        self._fcntl = fcntl_mod
        self._sleep = sleep
        self._clock = clock
        self._lock_wait_s = lock_wait_s

    def set_sleep(self, sleep: Callable[[float], None]) -> None:
        """Replace the sleep callable (used by `DDCWorker` so flock backoff and settles abort on `stop()`)."""
        self._sleep = sleep

    def _transaction(self, request: bytes, reply_len: int, settle_s: float) -> bytes:
        fd = self._os.open(self.path, os.O_RDWR)
        try:
            deadline = self._clock() + self._lock_wait_s
            delay = 0.01
            while True:
                try:
                    self._fcntl.flock(fd, self._fcntl.LOCK_EX | self._fcntl.LOCK_NB)
                    break
                except OSError as e:
                    if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                        raise
                    if self._clock() >= deadline:
                        raise BusBusy(e.errno, f"{self.path} locked by another DDC client") from e
                    self._sleep(delay)
                    delay = min(delay * 2, 0.1)
            self._fcntl.ioctl(fd, I2C_SLAVE, DDC_ADDR)
            self._os.write(fd, request)
            self._sleep(settle_s)  # held under the lock so no other client talks to a busy scaler
            return self._os.read(fd, reply_len) if reply_len else b""
        finally:
            self._os.close(fd)  # also drops the flock

    def get_vcp(self, code: int) -> tuple[int, int]:
        return parse_get_reply(self._transaction(build_get_request(code), 11, self.REPLY_DELAY_S), code)

    def set_vcp(self, code: int, value: int) -> None:
        self._transaction(build_set_request(code, value), 0, self.SET_SETTLE_S)

    def close(self) -> None:
        return None


# --------------------------------------------------------------------------- Linux


def _read_text(p: Path) -> str:
    try:
        return p.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return ""


def _linux_opener(bus_number: int) -> Callable[[], VCPTransport]:
    def open_() -> VCPTransport:
        return I2CTransport(bus_number)

    return open_


_I2C_RE = re.compile(r"(?:^|/)i2c-(\d+)$")


def _ddc_bus(conn: Path) -> int | None:
    """The connector's DDC i2c adapter: the `ddc` symlink (resolved; DP MST goes through drm_dp_aux*), else a child
    `i2c-N` directory. NVIDIA's proprietary driver often exposes neither (see README)."""
    try:
        m = _I2C_RE.search(os.path.realpath(conn / "ddc")) if (conn / "ddc").exists() else None
    except OSError:
        m = None
    if m is None:
        kids = sorted(conn.glob("i2c-*"))
        m = _I2C_RE.search(str(kids[0])) if kids else None
    return int(m.group(1)) if m else None


def linux_monitors(root: Path = DRM_ROOT) -> list[DDCMonitor]:
    out: list[DDCMonitor] = []
    if not root.is_dir():
        return out
    for conn in sorted(root.iterdir(), key=lambda p: p.name):
        if "-" not in conn.name or not (conn / "edid").exists():
            continue
        if _read_text(conn / "status") != "connected":
            continue
        try:
            raw = (conn / "edid").read_bytes()
        except OSError:
            continue
        if not raw:
            continue
        bus = _ddc_bus(conn)
        if bus is None:
            logger.debug("DDC: %s has no i2c adapter", conn.name)
            continue
        try:
            ident = parse_edid(raw)
        except EDIDError as e:
            logger.debug("DDC: %s: %s", conn.name, e)
            continue
        connector = conn.name  # "card1-DP-1": unique across GPUs; selectors also accept the bare "DP-1"
        out.append(
            DDCMonitor(
                edid=EDIDInfo(
                    manufacturer=ident.manufacturer,
                    product_code=ident.product_code,
                    model=ident.model,
                    serial=ident.serial,
                    connector=connector,
                    bus_id=f"/dev/i2c-{bus}",
                ),
                opener=_linux_opener(bus),
            )
        )
    return out


# --------------------------------------------------------------------------- Windows


def registry_key_from_device_path(path: str) -> str | None:
    r"""`\\?\DISPLAY#HPN3699#5&1a2b&0&UID4352#{guid}` -> `SYSTEM\CurrentControlSet\Enum\DISPLAY\HPN3699\5&1a2b&0&UID4352`.

    The enumerator is not always DISPLAY (indirect / USB displays); any `<enum>#<hwid>#<instance>#{guid}` maps."""
    parts = path.split("#")
    if len(parts) != 4 or not all(parts[:3]) or not parts[3].startswith("{"):
        return None
    enum = parts[0].rsplit("\\", 1)[-1]
    if not enum or "\\" in parts[1] or "\\" in parts[2]:
        return None
    return rf"SYSTEM\CurrentControlSet\Enum\{enum}\{parts[1]}\{parts[2]}"


# DISPLAYCONFIG_VIDEO_OUTPUT_TECHNOLOGY -> connector prefix (stable across boots, unlike \\.\DISPLAYn)
_OUTPUT_TECH = {0: "VGA", 1: "SVIDEO", 2: "COMPOSITE", 3: "COMPONENT", 4: "DVI", 5: "HDMI", 6: "LVDS",
                8: "D_JPN", 9: "SDI", 10: "DP", 11: "eDP", 12: "UDI", 13: "UDI", 14: "SDTV", 15: "Miracast",
                16: "Indirect", 17: "Indirect", 0x80000000: "Internal"}
EDID_IDS_VALID = 0x4  # DISPLAYCONFIG_TARGET_DEVICE_NAME_FLAGS.edidIdsValid


@dataclass(frozen=True)
class WinTarget:
    gdi_name: str  # \\.\DISPLAY1 (renumbers across boots; used only to pair with HMONITORs)
    device_path: str
    friendly_name: str
    manufacturer_id: int  # EDID bytes 8-9 as Windows stores them (byte 8 in the low byte); valid iff flags & 4
    product_code: int
    output_technology: int = 0
    connector_instance: int = 0
    flags: int = 0

    @property
    def connector(self) -> str:
        return f"{_OUTPUT_TECH.get(self.output_technology, 'OUT')}-{self.connector_instance}"


def pair_windows_targets(
    targets: list[WinTarget], physical: dict[str, list[tuple[Any, str]]]
) -> list[tuple[WinTarget, Any, str, bool]]:
    """Pair QueryDisplayConfig targets with physical monitors by GDI name, then by order within one GDI name.

    Returns (target, handle, description, ambiguous). Paired handles are removed from `physical`; what is left there
    is unpaired and the caller must destroy it.
    """
    by_gdi: dict[str, list[WinTarget]] = {}
    for t in targets:
        by_gdi.setdefault(t.gdi_name.upper(), []).append(t)
    out: list[tuple[WinTarget, Any, str, bool]] = []
    for gdi, ts in by_gdi.items():
        phys = physical.get(gdi, [])
        ambiguous = len(ts) > 1 or len(phys) > 1
        for t, (handle, desc) in zip(ts, phys, strict=False):
            out.append((t, handle, desc, ambiguous))
        del phys[: min(len(ts), len(phys))]
    return out


def _windows_edid(device_path: str) -> bytes:
    key = registry_key_from_device_path(device_path)
    if key is None:
        return b""
    import winreg  # type: ignore[import-not-found]

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key + r"\Device Parameters") as k:
            value, _kind = winreg.QueryValueEx(k, "EDID")
            return bytes(value)
    except OSError:
        return b""


def wstr(arr: Any) -> str:
    """A fixed WCHAR[N] field (declared as uint16 so layouts match Windows on every OS) -> str."""
    return bytes(arr).decode("utf-16-le", errors="replace").split("\0", 1)[0]


def win_structs() -> dict[str, Any]:
    """ctypes layouts for QueryDisplayConfig & co with fixed-width fields (UINT32 / WCHAR as uint16), so their sizes
    are the Windows sizes on any OS and tests can check them against MSDN."""
    import ctypes

    u32, i32, u16 = ctypes.c_uint32, ctypes.c_int32, ctypes.c_uint16

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", u32), ("HighPart", i32)]

    class RECT(ctypes.Structure):
        _fields_ = [("left", i32), ("top", i32), ("right", i32), ("bottom", i32)]

    class PathSource(ctypes.Structure):
        _fields_ = [("adapterId", LUID), ("id", u32), ("modeInfoIdx", u32), ("statusFlags", u32)]

    class Rational(ctypes.Structure):
        _fields_ = [("Numerator", u32), ("Denominator", u32)]

    class PathTarget(ctypes.Structure):
        _fields_ = [("adapterId", LUID), ("id", u32), ("modeInfoIdx", u32), ("outputTechnology", u32),
                    ("rotation", u32), ("scaling", u32), ("refreshRate", Rational), ("scanLineOrdering", u32),
                    ("targetAvailable", i32), ("statusFlags", u32)]

    class PathInfo(ctypes.Structure):
        _fields_ = [("sourceInfo", PathSource), ("targetInfo", PathTarget), ("flags", u32)]

    class ModeInfo(ctypes.Structure):  # the union payload is opaque: we never read modes
        _fields_ = [("infoType", u32), ("id", u32), ("adapterId", LUID), ("payload", ctypes.c_uint64 * 6)]

    class Header(ctypes.Structure):
        _fields_ = [("type", u32), ("size", u32), ("adapterId", LUID), ("id", u32)]

    class SourceName(ctypes.Structure):
        _fields_ = [("header", Header), ("viewGdiDeviceName", u16 * 32)]

    class TargetName(ctypes.Structure):
        _fields_ = [("header", Header), ("flags", u32), ("outputTechnology", u32), ("edidManufactureId", u16),
                    ("edidProductCodeId", u16), ("connectorInstance", u32),
                    ("monitorFriendlyDeviceName", u16 * 64), ("monitorDevicePath", u16 * 128)]

    class MonitorInfoEx(ctypes.Structure):
        _fields_ = [("cbSize", u32), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", u32),
                    ("szDevice", u16 * 32)]

    class PhysicalMonitor(ctypes.Structure):
        _fields_ = [("hPhysicalMonitor", ctypes.c_void_p), ("szPhysicalMonitorDescription", u16 * 128)]

    return {k: v for k, v in locals().items() if isinstance(v, type) and issubclass(v, ctypes.Structure)}


def _windows_query_targets() -> list[WinTarget]:  # pragma: no cover - Windows only
    import ctypes

    st = win_structs()
    PathInfo, ModeInfo, SourceName, TargetName = st["PathInfo"], st["ModeInfo"], st["SourceName"], st["TargetName"]
    QDC_ONLY_ACTIVE_PATHS = 0x2
    ERROR_INSUFFICIENT_BUFFER = 122
    GET_SOURCE_NAME, GET_TARGET_NAME = 1, 2
    user32 = ctypes.windll.user32

    for _attempt in range(5):
        n_paths, n_modes = ctypes.c_uint32(), ctypes.c_uint32()
        if user32.GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), ctypes.byref(n_modes)):
            return []
        paths = (PathInfo * n_paths.value)()
        modes = (ModeInfo * n_modes.value)()
        rc = user32.QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), paths, ctypes.byref(n_modes),
                                       modes, None)
        if rc == ERROR_INSUFFICIENT_BUFFER:  # topology changed between the two calls
            continue
        if rc:
            return []
        break
    else:
        return []

    out: list[WinTarget] = []
    for p in paths[: n_paths.value]:
        src = SourceName()
        src.header.type, src.header.size = GET_SOURCE_NAME, ctypes.sizeof(SourceName)
        src.header.adapterId, src.header.id = p.sourceInfo.adapterId, p.sourceInfo.id
        tgt = TargetName()
        tgt.header.type, tgt.header.size = GET_TARGET_NAME, ctypes.sizeof(TargetName)
        tgt.header.adapterId, tgt.header.id = p.targetInfo.adapterId, p.targetInfo.id
        if user32.DisplayConfigGetDeviceInfo(ctypes.byref(src.header)) or user32.DisplayConfigGetDeviceInfo(
            ctypes.byref(tgt.header)
        ):
            continue
        out.append(WinTarget(wstr(src.viewGdiDeviceName), wstr(tgt.monitorDevicePath), wstr(tgt.monitorFriendlyDeviceName),
                             tgt.edidManufactureId, tgt.edidProductCodeId, tgt.outputTechnology,
                             tgt.connectorInstance, tgt.flags))
    return out


def _windows_physical_monitors() -> dict[str, list[tuple[Any, str]]]:  # pragma: no cover - Windows only
    """GDI name -> [(physical monitor HANDLE, description)]. Caller destroys every handle it doesn't keep."""
    import ctypes
    from ctypes import wintypes

    st = win_structs()
    MonitorInfoEx, PhysicalMonitor = st["MonitorInfoEx"], st["PhysicalMonitor"]

    hmonitors: list[Any] = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                              wintypes.LPARAM)

    def _cb(hmon: Any, _hdc: Any, _rect: Any, _lp: Any) -> bool:
        hmonitors.append(hmon)
        return True

    ctypes.windll.user32.EnumDisplayMonitors(None, None, proc(_cb), 0)
    out: dict[str, list[tuple[Any, str]]] = {}
    dxva2 = ctypes.windll.dxva2
    for raw in hmonitors:
        hmon = wintypes.HMONITOR(raw)  # without argtypes ctypes would pass a 64-bit handle as a C int
        info = MonitorInfoEx()
        info.cbSize = ctypes.sizeof(MonitorInfoEx)
        if not ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            continue
        n = wintypes.DWORD()
        if not dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(hmon, ctypes.byref(n)) or not n.value:
            continue
        arr = (PhysicalMonitor * n.value)()
        if not dxva2.GetPhysicalMonitorsFromHMONITOR(hmon, n.value, arr):
            continue
        out.setdefault(wstr(info.szDevice).upper(), []).extend(
            (m.hPhysicalMonitor, wstr(m.szPhysicalMonitorDescription)) for m in arr
        )
    return out


def _destroy_physical_handle(handle: Any) -> None:  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes

    h = handle if isinstance(handle, wintypes.HANDLE) else wintypes.HANDLE(0 if handle is None else handle)
    ctypes.windll.dxva2.DestroyPhysicalMonitor(h)


def _destroy_physical(handles: list[Any]) -> None:  # pragma: no cover - Windows only
    for h in handles:
        _destroy_physical_handle(h)


def windows_identity(t: WinTarget, edid: bytes | None = None) -> EDIDInfo:
    """Registry EDID when readable, else the TARGET_NAME ids (only when Windows marks them valid)."""
    raw = _windows_edid(t.device_path) if edid is None else edid
    try:
        ident = parse_edid(raw)
        return EDIDInfo(manufacturer=ident.manufacturer, product_code=ident.product_code,
                        model=ident.model or t.friendly_name, serial=ident.serial, connector=t.connector,
                        bus_id=t.device_path)
    except EDIDError:
        valid = bool(t.flags & EDID_IDS_VALID)
        mid = t.manufacturer_id
        return EDIDInfo(manufacturer=pnp_id(mid & 0xFF, mid >> 8) if valid else "",
                        product_code=t.product_code if valid else None,
                        model=t.friendly_name, serial="", connector=t.connector, bus_id=t.device_path)


def open_windows_transport(
    device_path: str,
    *,
    get_physical: Callable[[], dict[str, list[tuple[Any, str]]]],
    get_targets: Callable[[], list[WinTarget]],
    make_transport: Callable[[Any, str, Callable[[Any], None]], VCPTransport],
    destroy: Callable[[list[Any]], None] = _destroy_physical,
    pair: Callable[
        [list[WinTarget], dict[str, list[tuple[Any, str]]]],
        list[tuple[WinTarget, Any, str, bool]],
    ] = pair_windows_targets,
) -> VCPTransport:
    """Open the VCP transport for `device_path`, destroying every handle not handed to a constructed transport."""
    physical = get_physical()
    to_destroy = [h for lst in physical.values() for h, _d in lst]
    try:
        keep: tuple[Any, str] | None = None
        for t, handle, desc, _amb in pair(get_targets(), physical):
            if keep is None and t.device_path == device_path:
                keep = (handle, desc)
        if keep is None:
            raise OSError(errno.ENODEV, f"monitor {device_path} is no longer attached")
        raw_handle, desc = keep
        handle = 0 if raw_handle is None else raw_handle  # c_void_p fields read 0 as None
        transport = make_transport(handle, desc, lambda h: destroy([h]))
        to_destroy.remove(raw_handle)
        return transport
    finally:
        if to_destroy:
            destroy(to_destroy)


def _windows_opener(device_path: str) -> Callable[[], VCPTransport]:  # pragma: no cover - Windows only
    """Re-enumerate on the worker thread and keep only this monitor's handle (thread affinity, see docstring)."""

    def open_() -> VCPTransport:
        _import_monitorcontrol_vcp()
        from monitorcontrol.vcp.vcp_windows import WindowsVCP  # type: ignore[import-not-found]

        class _OwnedWindowsVCP(WindowsVCP):
            def __del__(self) -> None:
                # Handle lifetime is owned by MonitorControlTransport.close() / open_windows_transport().
                pass

        def make_transport(handle: Any, desc: str, destroy_one: Callable[[Any], None]) -> VCPTransport:
            return MonitorControlTransport(_OwnedWindowsVCP(handle, desc), handle=handle, destroy=destroy_one)

        return open_windows_transport(
            device_path,
            get_physical=_windows_physical_monitors,
            get_targets=_windows_query_targets,
            make_transport=make_transport,
            destroy=_destroy_physical,
        )

    return open_


def windows_monitors() -> list[DDCMonitor]:  # pragma: no cover - Windows only
    targets = _windows_query_targets()
    physical = _windows_physical_monitors()
    pairs: list[tuple[WinTarget, Any, str, bool]] = []
    try:
        pairs = pair_windows_targets(targets, physical)
        return [DDCMonitor(edid=windows_identity(t), opener=_windows_opener(t.device_path), ambiguous=amb)
                for t, _h, _d, amb in pairs]
    finally:
        # Enumeration only identifies; the worker thread opens its own handles.
        _destroy_physical([h for _t, h, _d, _a in pairs])
        _destroy_physical([h for lst in physical.values() for h, _d in lst])


def enumerate_monitors() -> list[DDCMonitor]:
    """Monitors with an i2c/DDC path and readable EDID. Does not send any VCP traffic."""
    if sys.platform.startswith("linux"):
        return linux_monitors()
    if sys.platform == "win32":
        return windows_monitors()
    return []
