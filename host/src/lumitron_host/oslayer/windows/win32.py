"""Win32 constants, structures and function prototypes (ctypes), declared once.

Why ctypes and not pywin32: about 30 functions, all with explicit ``argtypes``/``restype`` here; no extra
~10 MB dependency or pywintypes DLL handling in the PyInstaller build; the app entry and the PySide6 host already
use ctypes.

Nothing touches ``ctypes.WinDLL`` at import time, so this module imports on Linux (CI, tests). ``api()`` builds the
prototypes on first use; tests replace it with ``set_api(fake)``.
"""

from __future__ import annotations

import ctypes
import threading
from types import SimpleNamespace
from typing import Any

# --- messages
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
WM_INPUT = 0x00FF
WM_POWERBROADCAST = 0x0218
WM_WTSSESSION_CHANGE = 0x02B1
WM_APP = 0x8000

# --- WM_POWERBROADCAST wParam
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_POWERSETTINGCHANGE = 0x8013

# --- WM_QUERYENDSESSION / WM_ENDSESSION lParam
ENDSESSION_CLOSEAPP = 0x00000001
ENDSESSION_CRITICAL = 0x40000000
ENDSESSION_LOGOFF = 0x80000000

# --- WM_WTSSESSION_CHANGE wParam
WTS_SESSION_LOCK = 0x7
WTS_SESSION_UNLOCK = 0x8
NOTIFY_FOR_THIS_SESSION = 0

DEVICE_NOTIFY_WINDOW_HANDLE = 0

# --- SetThreadExecutionState
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
ES_CONTINUOUS = 0x80000000

# --- misc
ERROR_ALREADY_EXISTS = 183
ERROR_CLASS_ALREADY_EXISTS = 1410
ERROR_INSUFFICIENT_BUFFER = 122
NO_ERROR = 0
SW_RESTORE = 9
ASFW_ANY = 0xFFFFFFFF
SYNCHRONIZE = 0x00100000
SM_SHUTTINGDOWN = 0x2000
WS_OVERLAPPED = 0x00000000
VK_LBUTTON, VK_RBUTTON, VK_MBUTTON = 0x01, 0x02, 0x04
CTRL_C_EVENT, CTRL_BREAK_EVENT, CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT = 0, 1, 2, 5, 6
MIB_IPNET_TYPE_DYNAMIC = 3
MIB_IPNET_TYPE_STATIC = 4
IF_TYPE_SOFTWARE_LOOPBACK = 24
IF_OPER_STATUS_UP = 1

# --- Raw Input (mouse scene)
HID_USAGE_PAGE_GENERIC = 0x01
HID_USAGE_GENERIC_MOUSE = 0x02
RIDEV_REMOVE = 0x00000001
RIDEV_INPUTSINK = 0x00000100
RID_INPUT = 0x10000003
RIM_TYPEMOUSE = 0
MOUSE_MOVE_ABSOLUTE = 0x01
MOUSE_VIRTUAL_DESKTOP = 0x02
RI_MOUSE_LEFT_BUTTON_DOWN, RI_MOUSE_LEFT_BUTTON_UP = 0x0001, 0x0002
RI_MOUSE_RIGHT_BUTTON_DOWN, RI_MOUSE_RIGHT_BUTTON_UP = 0x0004, 0x0008
RI_MOUSE_MIDDLE_BUTTON_DOWN, RI_MOUSE_MIDDLE_BUTTON_UP = 0x0010, 0x0020
RI_MOUSE_BUTTON_4_DOWN, RI_MOUSE_BUTTON_4_UP = 0x0040, 0x0080
RI_MOUSE_BUTTON_5_DOWN, RI_MOUSE_BUTTON_5_UP = 0x0100, 0x0200
RI_MOUSE_WHEEL = 0x0400
WHEEL_DELTA = 120
SM_CXSCREEN, SM_CYSCREEN = 0, 1
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
MONITOR_DEFAULTTONEAREST = 2

# --- process creation (DETACHED_PROCESS and CREATE_NO_WINDOW are mutually exclusive)
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000

# --- DPI
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
PROCESS_PER_MONITOR_DPI_AWARE = 2


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def from_string(cls, text: str) -> GUID:
        import uuid

        u = uuid.UUID(text)
        d4 = (ctypes.c_ubyte * 8)(*u.bytes[8:])
        return cls(u.time_low, u.time_mid, u.time_hi_version, d4)

    def __str__(self) -> str:
        import uuid

        return str(uuid.UUID(fields=(self.Data1, self.Data2, self.Data3, self.Data4[0], self.Data4[1],
                                     int.from_bytes(bytes(self.Data4[2:]), "big"))))


# {6FE69556-704A-47A0-8F24-C28D936FDA47}: 0 off, 1 on, 2 dimmed
GUID_CONSOLE_DISPLAY_STATE = "6fe69556-704a-47a0-8f24-c28d936fda47"


class POWERBROADCAST_SETTING(ctypes.Structure):
    _fields_ = [("PowerSetting", GUID), ("DataLength", ctypes.c_uint32), ("Data", ctypes.c_ubyte * 1)]


def power_setting_dword(lparam: int) -> tuple[str, int | None]:
    """(setting GUID, DWORD payload or None) from a PBT_POWERSETTINGCHANGE lParam."""
    pbs = POWERBROADCAST_SETTING.from_address(lparam)
    value = None
    if pbs.DataLength >= 4:
        value = ctypes.c_uint32.from_address(lparam + POWERBROADCAST_SETTING.Data.offset).value
    return str(pbs.PowerSetting), value


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("dwTime", ctypes.c_uint32)]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MIB_IPNETROW(ctypes.Structure):
    _fields_ = [("dwIndex", ctypes.c_uint32), ("dwPhysAddrLen", ctypes.c_uint32), ("bPhysAddr", ctypes.c_ubyte * 8),
                ("dwAddr", ctypes.c_uint32), ("dwType", ctypes.c_uint32)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", ctypes.c_uint32)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", ctypes.c_ushort), ("usUsage", ctypes.c_ushort), ("dwFlags", ctypes.c_uint32),
                ("hwndTarget", ctypes.c_void_p)]


class RAWINPUTDEVICELIST(ctypes.Structure):
    _fields_ = [("hDevice", ctypes.c_void_p), ("dwType", ctypes.c_uint32)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", ctypes.c_uint32), ("dwSize", ctypes.c_uint32), ("hDevice", ctypes.c_void_p),
                ("wParam", ctypes.c_size_t)]


class RAWMOUSE(ctypes.Structure):
    # usFlags, then a ULONG-aligned union { ULONG ulButtons; struct { USHORT usButtonFlags, usButtonData; } }
    _fields_ = [("usFlags", ctypes.c_ushort), ("_pad", ctypes.c_ushort), ("usButtonFlags", ctypes.c_ushort),
                ("usButtonData", ctypes.c_ushort), ("ulRawButtons", ctypes.c_uint32), ("lLastX", ctypes.c_int32),
                ("lLastY", ctypes.c_int32), ("ulExtraInformation", ctypes.c_uint32)]


class RAWINPUT_MOUSE(ctypes.Structure):
    """``RAWINPUT`` with only the mouse arm of its union (the only usage we register)."""
    _fields_ = [("header", RAWINPUTHEADER), ("mouse", RAWMOUSE)]


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class MIB_IF_ROW2(ctypes.Structure):
    # WCHAR[257] is UTF-16 (2 bytes each) on Windows; using c_uint16 keeps offsets identical on Linux tests.
    _fields_ = [
        ("InterfaceLuid", ctypes.c_uint64),
        ("InterfaceIndex", ctypes.c_uint32),
        ("InterfaceGuid", GUID),
        ("Alias", ctypes.c_uint16 * 257),
        ("Description", ctypes.c_uint16 * 257),
        ("PhysicalAddressLength", ctypes.c_uint32),
        ("PhysicalAddress", ctypes.c_ubyte * 32),
        ("PermanentPhysicalAddress", ctypes.c_ubyte * 32),
        ("Mtu", ctypes.c_uint32),
        ("Type", ctypes.c_uint32),
        ("TunnelType", ctypes.c_int32),
        ("MediaType", ctypes.c_int32),
        ("PhysicalMediumType", ctypes.c_int32),
        ("AccessType", ctypes.c_int32),
        ("DirectionType", ctypes.c_int32),
        ("InterfaceAndOperStatusFlags", ctypes.c_uint32),
        ("OperStatus", ctypes.c_int32),
        ("AdminStatus", ctypes.c_int32),
        ("MediaConnectState", ctypes.c_int32),
        ("NetworkGuid", GUID),
        ("ConnectionType", ctypes.c_int32),
        ("TransmitLinkSpeed", ctypes.c_uint64),
        ("ReceiveLinkSpeed", ctypes.c_uint64),
        ("InOctets", ctypes.c_uint64),
        ("InUcastPkts", ctypes.c_uint64),
        ("InNUcastPkts", ctypes.c_uint64),
        ("InDiscards", ctypes.c_uint64),
        ("InErrors", ctypes.c_uint64),
        ("InUnknownProtos", ctypes.c_uint64),
        ("InUcastOctets", ctypes.c_uint64),
        ("InMulticastOctets", ctypes.c_uint64),
        ("InBroadcastOctets", ctypes.c_uint64),
        ("OutOctets", ctypes.c_uint64),
        ("OutUcastPkts", ctypes.c_uint64),
        ("OutNUcastPkts", ctypes.c_uint64),
        ("OutDiscards", ctypes.c_uint64),
        ("OutErrors", ctypes.c_uint64),
        ("OutUcastOctets", ctypes.c_uint64),
        ("OutMulticastOctets", ctypes.c_uint64),
        ("OutBroadcastOctets", ctypes.c_uint64),
        ("OutQLen", ctypes.c_uint64),
    ]


class MIB_IF_TABLE2(ctypes.Structure):
    _fields_ = [("NumEntries", ctypes.c_uint32), ("Table", MIB_IF_ROW2 * 1)]


def parse_ipnet_table(buf: bytes) -> list[tuple[str, int]]:
    """``[(ipv4, dwType)]`` from a MIB_IPNETTABLE buffer (DWORD count, then rows)."""
    import socket
    import struct

    if len(buf) < 4:
        return []
    (count,) = struct.unpack_from("<I", buf, 0)
    row = ctypes.sizeof(MIB_IPNETROW)
    out = []
    for i in range(count):
        off = 4 + i * row
        if off + row > len(buf):
            break
        r = MIB_IPNETROW.from_buffer_copy(buf, off)
        out.append((socket.inet_ntoa(struct.pack("<I", r.dwAddr)), r.dwType))
    return out


_api: Any = None
_api_lock = threading.Lock()


def api() -> Any:
    """The process-wide prototype namespace (``user32``, ``kernel32``, ``wtsapi32``, ``iphlpapi``, ``WNDPROC``...)."""
    global _api
    with _api_lock:
        if _api is None:
            _api = _build()
        return _api


def set_api(fake: Any) -> None:
    """Replace (or with None, reset) the prototype namespace; for tests."""
    global _api
    with _api_lock:
        _api = fake


def _build() -> Any:  # pragma: no cover - Windows only
    import sys

    if sys.platform != "win32":
        raise OSError("Win32 APIs are only available on Windows")
    from ctypes import wintypes as w

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    HANDLER_ROUTINE = ctypes.WINFUNCTYPE(w.BOOL, w.DWORD)
    WNDENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [("cbSize", w.UINT), ("style", w.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE), ("hIcon", w.HICON),
                    ("hCursor", w.HANDLE), ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR),
                    ("lpszClassName", w.LPCWSTR), ("hIconSm", w.HICON)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
    iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)

    def proto(fn, restype, *argtypes):
        fn.restype = restype
        fn.argtypes = argtypes
        return fn

    proto(user32.RegisterClassExW, w.ATOM, ctypes.POINTER(WNDCLASSEXW))
    proto(user32.UnregisterClassW, w.BOOL, w.LPCWSTR, w.HINSTANCE)
    proto(user32.CreateWindowExW, w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
          ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
    proto(user32.DestroyWindow, w.BOOL, w.HWND)
    proto(user32.DefWindowProcW, LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    proto(user32.GetMessageW, w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
    proto(user32.TranslateMessage, w.BOOL, ctypes.POINTER(w.MSG))
    proto(user32.DispatchMessageW, LRESULT, ctypes.POINTER(w.MSG))
    proto(user32.PostMessageW, w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    proto(user32.PostQuitMessage, None, ctypes.c_int)
    proto(user32.RegisterSuspendResumeNotification, w.HANDLE, w.HANDLE, w.DWORD)
    proto(user32.UnregisterSuspendResumeNotification, w.BOOL, w.HANDLE)
    proto(user32.RegisterPowerSettingNotification, w.HANDLE, w.HANDLE, ctypes.POINTER(GUID), w.DWORD)
    proto(user32.UnregisterPowerSettingNotification, w.BOOL, w.HANDLE)
    proto(user32.ShutdownBlockReasonCreate, w.BOOL, w.HWND, w.LPCWSTR)
    proto(user32.ShutdownBlockReasonDestroy, w.BOOL, w.HWND)
    proto(user32.GetLastInputInfo, w.BOOL, ctypes.POINTER(LASTINPUTINFO))
    proto(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
    proto(user32.GetCursorPos, w.BOOL, ctypes.POINTER(POINT))
    proto(user32.MonitorFromPoint, w.HMONITOR, POINT, w.DWORD)
    proto(user32.GetMonitorInfoW, w.BOOL, w.HMONITOR, ctypes.POINTER(MONITORINFO))
    proto(user32.RegisterRawInputDevices, w.BOOL, ctypes.POINTER(RAWINPUTDEVICE), w.UINT, w.UINT)
    proto(user32.GetRawInputData, w.UINT, w.HANDLE, w.UINT, w.LPVOID, ctypes.POINTER(w.UINT), w.UINT)
    proto(user32.GetRawInputDeviceList, w.UINT, ctypes.POINTER(RAWINPUTDEVICELIST), ctypes.POINTER(w.UINT), w.UINT)
    proto(user32.GetAsyncKeyState, ctypes.c_short, ctypes.c_int)
    proto(user32.FindWindowW, w.HWND, w.LPCWSTR, w.LPCWSTR)
    proto(user32.IsIconic, w.BOOL, w.HWND)
    proto(user32.ShowWindow, w.BOOL, w.HWND, ctypes.c_int)
    proto(user32.SetForegroundWindow, w.BOOL, w.HWND)
    proto(user32.AllowSetForegroundWindow, w.BOOL, w.DWORD)
    proto(user32.EnumWindows, w.BOOL, WNDENUMPROC, w.LPARAM)
    proto(user32.IsWindowVisible, w.BOOL, w.HWND)
    proto(user32.GetWindowTextLengthW, ctypes.c_int, w.HWND)
    proto(user32.GetWindowTextW, ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
    proto(user32.GetWindowThreadProcessId, w.DWORD, w.HWND, ctypes.POINTER(w.DWORD))
    try:  # Windows 10 1703+
        proto(user32.SetProcessDpiAwarenessContext, w.BOOL, ctypes.c_void_p)
    except AttributeError:
        pass
    proto(kernel32.GetModuleHandleW, w.HMODULE, w.LPCWSTR)
    proto(kernel32.GetTickCount, w.DWORD)
    proto(kernel32.SetThreadExecutionState, w.DWORD, w.DWORD)
    proto(kernel32.SetConsoleCtrlHandler, w.BOOL, HANDLER_ROUTINE, w.BOOL)
    proto(kernel32.GetConsoleWindow, w.HWND)
    proto(kernel32.CreateMutexW, w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR)
    proto(kernel32.OpenMutexW, w.HANDLE, w.DWORD, w.BOOL, w.LPCWSTR)
    proto(kernel32.CloseHandle, w.BOOL, w.HANDLE)
    proto(kernel32.GetSystemTimes, w.BOOL, ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME))
    proto(kernel32.GlobalMemoryStatusEx, w.BOOL, ctypes.POINTER(MEMORYSTATUSEX))
    proto(wtsapi32.WTSRegisterSessionNotification, w.BOOL, w.HWND, w.DWORD)
    proto(wtsapi32.WTSUnRegisterSessionNotification, w.BOOL, w.HWND)
    proto(iphlpapi.GetIpNetTable, w.ULONG, ctypes.c_void_p, ctypes.POINTER(w.ULONG), w.BOOL)
    proto(iphlpapi.GetIfTable2, w.ULONG, ctypes.POINTER(ctypes.c_void_p))
    proto(iphlpapi.FreeMibTable, None, ctypes.c_void_p)
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        proto(shcore.SetProcessDpiAwareness, ctypes.c_long, ctypes.c_int)
    except OSError:
        shcore = None
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        proto(shell32.SetCurrentProcessExplicitAppUserModelID, ctypes.c_long, w.LPCWSTR)
    except OSError:
        shell32 = None

    return SimpleNamespace(
        user32=user32, kernel32=kernel32, wtsapi32=wtsapi32, iphlpapi=iphlpapi, shcore=shcore, shell32=shell32,
        WNDPROC=WNDPROC, WNDCLASSEXW=WNDCLASSEXW, HANDLER_ROUTINE=HANDLER_ROUTINE, WNDENUMPROC=WNDENUMPROC, MSG=w.MSG, ULONG=w.ULONG,
        get_last_error=ctypes.get_last_error, DWORD=w.DWORD,
    )
