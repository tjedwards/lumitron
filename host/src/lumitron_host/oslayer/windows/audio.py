"""Audio outputs on Windows: list playback endpoints, switch the default one, mute them (Core Audio over ctypes).

The Linux backend drives PipeWire through ``pactl``; here the same three operations go through the Core Audio COM
interfaces, called straight through their vtables with ``ctypes`` (no comtypes / pycaw dependency):

- ``IMMDeviceEnumerator`` lists active render endpoints and names the default one;
- ``IPropertyStore`` gives each endpoint's names (``PKEY_Device_FriendlyName`` "Speakers (Realtek Audio)",
  ``PKEY_Device_DeviceDesc`` "Speakers" -- the short default label);
- ``IAudioEndpointVolume`` reads and sets mute;
- ``IPolicyConfig`` sets the default endpoint. It is undocumented but stable since Windows 7 and is what the Sound
  settings page and every output-switcher tool use; Windows moves apps that follow the default device by itself,
  so there is no stream moving step like ``pactl move-sink-input``.

A sink's ``name`` is the endpoint id (``{0.0.0.00000000}.{guid}``), stable across reboots, so ``[audio]
quick_sinks`` and labels in config.toml keep working. Every COM call runs on one dedicated MTA thread.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import ctypes
import logging
import uuid
from ctypes import wintypes
from typing import Any

from ..base import AudioBackend

logger = logging.getLogger("lumitron_host.audio")

E_RENDER = 0
DEVICE_STATE_ACTIVE = 1
ROLES = (0, 1, 2)                   # eConsole, eMultimedia, eCommunications: all follow a switch
CLSCTX_ALL = 23
STGM_READ = 0
COINIT_MULTITHREADED = 0
VT_LPWSTR = 31


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def of(cls, s: str) -> GUID:
        return cls.from_buffer_copy(uuid.UUID(s).bytes_le)


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("ptr", ctypes.c_void_p), ("pad", ctypes.c_void_p)]


CLSID_MMDeviceEnumerator = GUID.of("BCDE0395-E52F-467C-8E3D-C4579291692E")
IID_IMMDeviceEnumerator = GUID.of("A95664D2-9614-4F35-A746-DE8DB63617E6")
IID_IAudioEndpointVolume = GUID.of("5CDF2C82-841E-4546-9722-0CF74078229A")
CLSID_PolicyConfigClient = GUID.of("870AF99C-171D-4F9E-AF0D-E63DF40C2BC9")
IID_IPolicyConfig = GUID.of("F8679F50-850A-41CF-9C72-430F290290C8")
PKEY_Device_FriendlyName = PROPERTYKEY(GUID.of("A45C254E-DF1C-4EFD-8020-67D146A850E0"), 14)
PKEY_Device_DeviceDesc = PROPERTYKEY(GUID.of("A45C254E-DF1C-4EFD-8020-67D146A850E0"), 2)


def _method(obj: ctypes.c_void_p, index: int, *argtypes: Any) -> Any:
    """Bound vtable method ``index`` of COM object ``obj``; a failed HRESULT raises OSError."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)
    fn = proto(vtbl[index])
    return lambda *args: fn(obj, *args)


def _release(obj: ctypes.c_void_p | None) -> None:
    if obj:
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])(obj)


def short_label(desc: str, friendly: str) -> str:
    """The pill's default label: the endpoint's own short name ("Speakers", "LG TV SSCR2"), 22 chars at most."""
    label = (desc or friendly or "Audio").strip()
    return label if len(label) <= 22 else label[:21].rstrip() + "…"


def device_part(friendly: str) -> str:
    """"Speakers (NVIDIA Broadcast)" -> "NVIDIA Broadcast": tells apart endpoints sharing a short name."""
    if friendly.endswith(")") and " (" in friendly:
        return friendly[friendly.index(" (") + 2:-1].strip()
    return ""


class CoreAudio:
    """Blocking Core Audio calls; use from one thread only (``Win32Audio`` owns that thread)."""

    def __init__(self) -> None:
        self._ole32 = ctypes.WinDLL("ole32")
        self._ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        self._ole32.PropVariantClear.argtypes = [ctypes.POINTER(PROPVARIANT)]
        hr = self._ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        if hr < 0 and hr != -2147417850:  # RPC_E_CHANGED_MODE: already initialised differently, still usable
            raise OSError(f"CoInitializeEx failed: {hr:#x}")
        self._enum = self._create(CLSID_MMDeviceEnumerator, IID_IMMDeviceEnumerator)

    def _create(self, clsid: GUID, iid: GUID) -> ctypes.c_void_p:
        obj = ctypes.c_void_p()
        hr = self._ole32.CoCreateInstance(ctypes.byref(clsid), None, CLSCTX_ALL, ctypes.byref(iid), ctypes.byref(obj))
        if hr < 0:
            raise OSError(f"CoCreateInstance failed: {hr & 0xFFFFFFFF:#x}")
        return obj

    def _device_id(self, dev: ctypes.c_void_p) -> str:
        p = ctypes.c_wchar_p()
        _method(dev, 5, ctypes.POINTER(ctypes.c_wchar_p))(ctypes.byref(p))
        try:
            return p.value or ""
        finally:
            self._ole32.CoTaskMemFree(ctypes.cast(p, ctypes.c_void_p))

    def _prop(self, store: ctypes.c_void_p, key: PROPERTYKEY) -> str:
        pv = PROPVARIANT()
        try:
            _method(store, 5, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(ctypes.byref(key),
                                                                                       ctypes.byref(pv))
        except OSError:
            return ""
        try:
            return ctypes.wstring_at(pv.ptr) if pv.vt == VT_LPWSTR and pv.ptr else ""
        finally:
            self._ole32.PropVariantClear(ctypes.byref(pv))

    def _volume(self, dev: ctypes.c_void_p) -> ctypes.c_void_p:
        vol = ctypes.c_void_p()
        _method(dev, 3, ctypes.POINTER(GUID), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
            ctypes.byref(IID_IAudioEndpointVolume), CLSCTX_ALL, None, ctypes.byref(vol))
        return vol

    def _devices(self) -> list[ctypes.c_void_p]:
        coll = ctypes.c_void_p()
        _method(self._enum, 3, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(
            E_RENDER, DEVICE_STATE_ACTIVE, ctypes.byref(coll))
        try:
            count = wintypes.UINT()
            _method(coll, 3, ctypes.POINTER(wintypes.UINT))(ctypes.byref(count))
            out = []
            for i in range(count.value):
                dev = ctypes.c_void_p()
                _method(coll, 4, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))(i, ctypes.byref(dev))
                out.append(dev)
            return out
        finally:
            _release(coll)

    def default_id(self) -> str:
        dev = ctypes.c_void_p()
        try:
            _method(self._enum, 4, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
                E_RENDER, 1, ctypes.byref(dev))  # eMultimedia: what the volume flyout shows
        except OSError:
            return ""  # no output device at all
        try:
            return self._device_id(dev)
        finally:
            _release(dev)

    def list_outputs(self) -> list[dict[str, Any]]:
        out = []
        for dev in self._devices():
            try:
                store = ctypes.c_void_p()
                _method(dev, 4, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(STGM_READ, ctypes.byref(store))
                try:
                    friendly = self._prop(store, PKEY_Device_FriendlyName)
                    desc = self._prop(store, PKEY_Device_DeviceDesc)
                finally:
                    _release(store)
                muted = False
                try:
                    vol = self._volume(dev)
                    try:
                        b = wintypes.BOOL()
                        _method(vol, 15, ctypes.POINTER(wintypes.BOOL))(ctypes.byref(b))
                        muted = bool(b.value)
                    finally:
                        _release(vol)
                except OSError:
                    pass
                out.append({"id": self._device_id(dev), "friendly": friendly, "desc": desc, "muted": muted})
            finally:
                _release(dev)
        return out

    def set_default(self, device_id: str) -> None:
        policy = self._create(CLSID_PolicyConfigClient, IID_IPolicyConfig)
        try:
            set_default = _method(policy, 13, wintypes.LPCWSTR, ctypes.c_int)
            for role in ROLES:
                set_default(device_id, role)
        finally:
            _release(policy)

    def set_mute_all(self, muted: bool) -> int:
        n = 0
        for dev in self._devices():
            try:
                vol = self._volume(dev)
                try:
                    _method(vol, 14, wintypes.BOOL, ctypes.c_void_p)(bool(muted), None)
                    n += 1
                finally:
                    _release(vol)
            except OSError as e:
                logger.warning("Setting mute on an audio output failed: %s", e)
            finally:
                _release(dev)
        return n


class Win32Audio(AudioBackend):
    """``AudioBackend`` over ``CoreAudio`` on its own thread. ``available`` turns False if COM cannot start."""

    available = True

    def __init__(self, factory: Any = CoreAudio) -> None:
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="lumitron-audio")
        self._factory = factory
        self._ca: Any = None

    def _core(self) -> Any:
        if self._ca is None:
            self._ca = self._factory()
        return self._ca

    async def _run(self, fn_name: str, *args: Any) -> Any:
        def call() -> Any:
            return getattr(self._core(), fn_name)(*args)

        return await asyncio.get_running_loop().run_in_executor(self._pool, call)

    async def list_sinks(self) -> tuple[list[dict[str, Any]], str]:
        try:
            outputs = await self._run("list_outputs")
            default = await self._run("default_id")
        except OSError as e:
            logger.debug("Listing Windows audio outputs failed: %s", e)
            return [], ""
        dupes = {d for d in (o["desc"] for o in outputs) if [x["desc"] for x in outputs].count(d) > 1}
        sinks = [
            {
                "name": o["id"],
                "description": o["friendly"] or o["desc"] or o["id"],
                "default_label": short_label(device_part(o["friendly"]) if o["desc"] in dupes else o["desc"],
                                             o["friendly"]),
                "active": o["id"] == default,
                "muted": o["muted"],
            }
            for o in outputs if o["id"]
        ]
        return sinks, default

    async def set_default_sink(self, sink_name: str, unmute_all: bool = True) -> None:
        target = sink_name.strip()
        if not target:
            raise ValueError("Missing sink name")
        await self._run("set_default", target)
        if unmute_all:
            await self.set_all_sinks_mute(False)
        logger.info("Switched default audio output to %s", target)

    async def set_all_sinks_mute(self, muted: bool) -> None:
        n = await self._run("set_mute_all", muted)
        logger.info("Set global audio mute -> %d (%d outputs)", int(muted), n)
