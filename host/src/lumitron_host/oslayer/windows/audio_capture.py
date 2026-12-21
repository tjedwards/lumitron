"""Windows WASAPI loopback audio capture via ctypes COM (no pycaw / comtypes dependency).

Captures the default render endpoint in shared loopback mode (``AUDCLNT_STREAMFLAGS_LOOPBACK``)
using its native mix format, downmixes to mono, and resamples to ``sample_rate`` (default 16 kHz)
as float32 samples in [-1, 1]. Uses numpy as an optional fast path when installed.

Every Windows-only call (``ctypes.WinDLL``, ``ctypes.WINFUNCTYPE``) is deferred until ``start()``,
so this module imports cleanly on Linux for tests.
"""

from __future__ import annotations

import array
import ctypes
import logging
import sys
import threading
import time
import uuid
from typing import Any

from ..base import AudioCapture

logger = logging.getLogger("lumitron_host.oslayer.windows.audio_capture")

DEFAULT_SAMPLE_RATE = 16000
POLL_SLEEP_S = 0.010
# A loopback stream stays on its endpoint when the user picks another default output, so re-check the default
# this often and end the stream (read() -> None) on a change; AudioLinkSender then reopens it on the new one.
DEVICE_CHECK_S = 1.0
BUFFER_DURATION_HNS = 1_000_000  # 100 ms in 100-ns REFERENCE_TIME units

E_RENDER = 0
E_MULTIMEDIA = 1
CLSCTX_ALL = 23
COINIT_MULTITHREADED = 0
RPC_E_CHANGED_MODE = -2147417850

AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_BUFFERFLAGS_SILENT = 0x00000002

WAVE_FORMAT_PCM = 1
WAVE_FORMAT_IEEE_FLOAT = 3
WAVE_FORMAT_EXTENSIBLE = 0xFFFE

_INV_S16 = 1.0 / 32768.0
_INV_S32 = 1.0 / 2147483648.0

_SUBTYPE_PCM_UUID = uuid.UUID("00000001-0000-0010-8000-00AA00389B71")
_SUBTYPE_IEEE_FLOAT_UUID = uuid.UUID("00000003-0000-0010-8000-00AA00389B71")


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def of(cls, s: str) -> GUID:
        return cls.from_buffer_copy(uuid.UUID(s).bytes_le)

    def to_uuid(self) -> uuid.UUID:
        return uuid.UUID(bytes_le=bytes(self))


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", ctypes.c_ushort),
        ("nChannels", ctypes.c_ushort),
        ("nSamplesPerSec", ctypes.c_uint32),
        ("nAvgBytesPerSec", ctypes.c_uint32),
        ("nBlockAlign", ctypes.c_ushort),
        ("wBitsPerSample", ctypes.c_ushort),
        ("cbSize", ctypes.c_ushort),
    ]


class WAVEFORMATEXTENSIBLE(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("Format", WAVEFORMATEX),
        ("wValidBitsPerSample", ctypes.c_ushort),
        ("dwChannelMask", ctypes.c_uint32),
        ("SubFormat", GUID),
    ]


CLSID_MMDeviceEnumerator = GUID.of("BCDE0395-E52F-467C-8E3D-C4579291692E")
IID_IMMDeviceEnumerator = GUID.of("A95664D2-9614-4F35-A746-DE8DB63617E6")
IID_IAudioClient = GUID.of("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2")
IID_IAudioCaptureClient = GUID.of("C8ADBD64-E71E-48A0-A4DE-185C395CD317")


def decode_mix_format(raw_bytes: bytes) -> tuple[int, int, int, bool]:
    """Parse ``WAVEFORMATEX`` / ``WAVEFORMATEXTENSIBLE`` bytes.

    Returns ``(sample_rate, channels, bits_per_sample, is_float)``.
    """
    if len(raw_bytes) < ctypes.sizeof(WAVEFORMATEX):
        raise ValueError(f"WAVEFORMATEX buffer too short: {len(raw_bytes)} bytes")
    wfx = WAVEFORMATEX.from_buffer_copy(raw_bytes[: ctypes.sizeof(WAVEFORMATEX)])
    tag = int(wfx.wFormatTag)
    channels = int(wfx.nChannels)
    rate = int(wfx.nSamplesPerSec)
    bits = int(wfx.wBitsPerSample)
    if tag == WAVE_FORMAT_IEEE_FLOAT:
        return rate, channels, bits, True
    if tag == WAVE_FORMAT_PCM:
        return rate, channels, bits, False
    if tag == WAVE_FORMAT_EXTENSIBLE:
        if len(raw_bytes) < ctypes.sizeof(WAVEFORMATEXTENSIBLE):
            raise ValueError("WAVEFORMATEXTENSIBLE buffer too short")
        ext = WAVEFORMATEXTENSIBLE.from_buffer_copy(raw_bytes[: ctypes.sizeof(WAVEFORMATEXTENSIBLE)])
        sub = ext.SubFormat.to_uuid()
        if sub == _SUBTYPE_IEEE_FLOAT_UUID:
            return rate, channels, bits, True
        if sub == _SUBTYPE_PCM_UUID:
            return rate, channels, bits, False
        raise ValueError(f"Unsupported WAVEFORMATEXTENSIBLE subtype: {sub}")
    raise ValueError(f"Unsupported wave format tag: {tag:#x}")


def mix_bytes_to_mono_resample(
    data: bytes,
    nframes: int,
    channels: int,
    bits_per_sample: int,
    is_float: bool,
    src_rate: int,
    dst_rate: int,
    *,
    silent: bool = False,
    phase: float = 0.0,
) -> tuple[array.array[float], float]:
    """Convert interleaved WASAPI mix-format bytes to mono float32 resampled to ``dst_rate``.

    Returns ``(samples, next_phase)`` so consecutive packets resample without clicks/drift.
    """
    if nframes <= 0 or channels <= 0 or src_rate <= 0 or dst_rate <= 0:
        return array.array("f"), phase

    ratio = src_rate / float(dst_rate)

    if silent:
        if abs(ratio - 1.0) < 1e-6:
            return array.array("f", [0.0]) * nframes, 0.0
        count = 0
        pos = phase
        limit = float(nframes)
        while pos < limit:
            count += 1
            pos += ratio
        return array.array("f", [0.0]) * count, pos - limit

    np_mod = _try_numpy()
    if np_mod is not None:
        return _convert_numpy(np_mod, data, nframes, channels, bits_per_sample, is_float, ratio, phase)
    return _convert_python(data, nframes, channels, bits_per_sample, is_float, ratio, phase)


def _try_numpy() -> Any:
    try:
        import numpy as np  # type: ignore[import-not-found]

        return np
    except ImportError:
        return None


def _convert_numpy(
    np: Any,
    data: bytes,
    nframes: int,
    channels: int,
    bits_per_sample: int,
    is_float: bool,
    ratio: float,
    phase: float,
) -> tuple[array.array[float], float]:
    sample_count = nframes * channels
    if is_float and bits_per_sample == 32:
        raw = np.frombuffer(data, dtype="<f4", count=sample_count).astype(np.float32, copy=False)
    elif not is_float and bits_per_sample == 16:
        raw = np.frombuffer(data, dtype="<i2", count=sample_count).astype(np.float32) * _INV_S16
    elif not is_float and bits_per_sample == 32:
        raw = np.frombuffer(data, dtype="<i4", count=sample_count).astype(np.float32) * _INV_S32
    else:
        raise ValueError(f"Unsupported mix format: float={is_float}, bits={bits_per_sample}")

    mono = raw.reshape(nframes, channels).mean(axis=1) if channels > 1 else raw
    if abs(ratio - 1.0) < 1e-6:
        out = array.array("f")
        out.frombytes(np.ascontiguousarray(mono, dtype=np.float32).tobytes())
        return out, 0.0

    # Box-average downsampling when ratio >= 1.5 helps suppress aliasing above dst_rate / 2.
    positions = np.arange(phase, float(nframes), ratio, dtype=np.float64)
    if positions.size == 0:
        return array.array("f"), phase - float(nframes)
    next_phase = float(positions[-1] + ratio - float(nframes))
    if ratio >= 1.5:
        starts = np.clip(positions.astype(np.int64), 0, nframes - 1)
        stops = np.clip(np.ceil(positions + ratio).astype(np.int64), starts + 1, nframes)
        csum = np.empty(nframes + 1, dtype=np.float64)
        csum[0] = 0.0
        np.cumsum(mono, out=csum[1:])
        resampled = ((csum[stops] - csum[starts]) / (stops - starts)).astype(np.float32)
    else:
        idx = np.arange(nframes, dtype=np.float64)
        resampled = np.interp(positions, idx, mono).astype(np.float32)
    out = array.array("f")
    out.frombytes(np.ascontiguousarray(resampled, dtype=np.float32).tobytes())
    return out, max(0.0, next_phase)


def _convert_python(
    data: bytes,
    nframes: int,
    channels: int,
    bits_per_sample: int,
    is_float: bool,
    ratio: float,
    phase: float,
) -> tuple[array.array[float], float]:
    bytes_per_sample = bits_per_sample // 8
    need = nframes * channels * bytes_per_sample
    buf = data[:need]
    if is_float and bits_per_sample == 32:
        raw = array.array("f")
        raw.frombytes(buf)
        if sys.byteorder != "little":
            raw.byteswap()
        scale = 1.0
    elif not is_float and bits_per_sample == 16:
        raw_i = array.array("h")
        raw_i.frombytes(buf)
        if sys.byteorder != "little":
            raw_i.byteswap()
        raw = raw_i  # type: ignore[assignment]
        scale = _INV_S16
    elif not is_float and bits_per_sample == 32:
        raw_i32 = array.array("i")
        raw_i32.frombytes(buf)
        if sys.byteorder != "little":
            raw_i32.byteswap()
        raw = raw_i32  # type: ignore[assignment]
        scale = _INV_S32
    else:
        raise ValueError(f"Unsupported mix format: float={is_float}, bits={bits_per_sample}")

    if channels == 1:
        mono = [v * scale for v in raw] if scale != 1.0 else list(raw)
    else:
        inv_ch = scale / channels
        mono = [sum(raw[i : i + channels]) * inv_ch for i in range(0, nframes * channels, channels)]

    if abs(ratio - 1.0) < 1e-6:
        return array.array("f", mono), 0.0

    out = array.array("f")
    pos = phase
    limit = float(nframes)
    if ratio >= 1.5:
        while pos < limit:
            i0 = int(pos)
            i1 = min(nframes, max(i0 + 1, int(pos + ratio + 0.999999)))
            out.append(sum(mono[i0:i1]) / (i1 - i0))
            pos += ratio
    else:
        last = nframes - 1
        while pos < limit:
            i0 = int(pos)
            frac = pos - i0
            i1 = i0 + 1 if i0 < last else last
            out.append(mono[i0] + (mono[i1] - mono[i0]) * frac)
            pos += ratio
    return out, max(0.0, pos - limit)


def _method(obj: ctypes.c_void_p, index: int, *argtypes: Any) -> Any:
    """Bound vtable method ``index`` of COM object ``obj``; failed HRESULT raises OSError."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)
    fn = proto(vtbl[index])
    return lambda *args: fn(obj, *args)


def _release(obj: ctypes.c_void_p | None) -> None:
    if obj:
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])(obj)


class WindowsAudioCapture(AudioCapture):
    """WASAPI shared-mode loopback capture on the default render endpoint."""

    supported = True

    def __init__(
        self,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        *,
        poll_sleep_s: float = POLL_SLEEP_S,
        device_check_s: float = DEVICE_CHECK_S,
        clock: Any = time.monotonic,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self._poll_sleep_s = max(0.002, float(poll_sleep_s))
        self._device_check_s = float(device_check_s)
        self._clock = clock
        self._enum: ctypes.c_void_p | None = None
        self._dev_id: str | None = None
        self._next_device_check = 0.0
        self._stop_event = threading.Event()
        self._owner_tid: int | None = None
        self._ole32: Any = None
        self._dev: ctypes.c_void_p | None = None
        self._client: ctypes.c_void_p | None = None
        self._capture: ctypes.c_void_p | None = None
        self._mix_rate = 0
        self._mix_channels = 0
        self._mix_bits = 0
        self._mix_is_float = True
        self._mix_block_align = 0
        self._phase = 0.0
        self._com_init = False

    def start(self) -> None:
        self._stop_event.clear()
        self._phase = 0.0
        self._owner_tid = threading.get_ident()
        ole32 = ctypes.WinDLL("ole32")
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        hr = ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        if hr < 0 and hr != RPC_E_CHANGED_MODE:
            raise OSError(f"CoInitializeEx failed: {hr & 0xFFFFFFFF:#x}")
        self._com_init = hr >= 0
        self._ole32 = ole32

        enum = ctypes.c_void_p()
        try:
            hr = ole32.CoCreateInstance(
                ctypes.byref(CLSID_MMDeviceEnumerator),
                None,
                CLSCTX_ALL,
                ctypes.byref(IID_IMMDeviceEnumerator),
                ctypes.byref(enum),
            )
            if hr < 0:
                raise OSError(f"CoCreateInstance(MMDeviceEnumerator) failed: {hr & 0xFFFFFFFF:#x}")

            dev = ctypes.c_void_p()
            _method(enum, 4, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
                E_RENDER, E_MULTIMEDIA, ctypes.byref(dev)
            )
            self._dev = dev
            self._enum, enum = enum, ctypes.c_void_p()  # kept for the default-device check; released in cleanup
            self._dev_id = self._device_id(dev)
            self._next_device_check = self._clock() + self._device_check_s

            client = ctypes.c_void_p()
            _method(
                dev,
                3,
                ctypes.POINTER(GUID),
                ctypes.c_uint32,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )(ctypes.byref(IID_IAudioClient), CLSCTX_ALL, None, ctypes.byref(client))
            self._client = client

            fmt_ptr = ctypes.c_void_p()
            _method(client, 8, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(fmt_ptr))
            try:
                base_size = ctypes.sizeof(WAVEFORMATEX)
                base_bytes = ctypes.string_at(fmt_ptr, base_size)
                wfx = WAVEFORMATEX.from_buffer_copy(base_bytes)
                full_size = base_size + int(wfx.cbSize)
                full_bytes = ctypes.string_at(fmt_ptr, full_size) if wfx.cbSize else base_bytes
                rate, ch, bits, is_float = decode_mix_format(full_bytes)
                self._mix_rate = rate
                self._mix_channels = ch
                self._mix_bits = bits
                self._mix_is_float = is_float
                self._mix_block_align = int(wfx.nBlockAlign) or (ch * (bits // 8))
                # Initialize in shared loopback mode using the endpoint's native mix format.
                _method(
                    client,
                    3,
                    ctypes.c_int,
                    ctypes.c_uint32,
                    ctypes.c_int64,
                    ctypes.c_int64,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                )(
                    AUDCLNT_SHAREMODE_SHARED,
                    AUDCLNT_STREAMFLAGS_LOOPBACK,
                    BUFFER_DURATION_HNS,
                    0,
                    fmt_ptr,
                    None,
                )
            finally:
                ole32.CoTaskMemFree(fmt_ptr)

            capture = ctypes.c_void_p()
            _method(client, 14, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(
                ctypes.byref(IID_IAudioCaptureClient), ctypes.byref(capture)
            )
            self._capture = capture
            _method(client, 10)()  # IAudioClient::Start
            logger.info(
                "WASAPI loopback started (%d Hz, %d ch, %d-bit %s -> %d Hz mono)",
                self._mix_rate,
                self._mix_channels,
                self._mix_bits,
                "float" if self._mix_is_float else "pcm",
                self.sample_rate,
            )
        except Exception:
            self._cleanup_com()
            raise
        finally:
            _release(enum)

    def _device_id(self, dev: ctypes.c_void_p | None) -> str | None:
        """IMMDevice::GetId (vtable 5), or None."""
        if not dev or self._ole32 is None:
            return None
        pwstr = ctypes.c_void_p()
        try:
            _method(dev, 5, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(pwstr))
            return ctypes.wstring_at(pwstr.value) if pwstr.value else None
        except OSError:
            return None
        finally:
            if pwstr.value:
                self._ole32.CoTaskMemFree(pwstr)

    def _default_endpoint_id(self) -> str | None:
        """Id of the current default render endpoint, or None if it cannot be read (no output device)."""
        if not self._enum:
            return None
        dev = ctypes.c_void_p()
        try:
            _method(self._enum, 4, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
                E_RENDER, E_MULTIMEDIA, ctypes.byref(dev)
            )
            return self._device_id(dev)
        except OSError:
            return None
        finally:
            _release(dev)

    def _default_device_changed(self) -> bool:
        """Rate-limited: True once the default output is no longer the endpoint this stream captures."""
        now = self._clock()
        if self._dev_id is None or now < self._next_device_check:
            return False
        self._next_device_check = now + self._device_check_s
        current = self._default_endpoint_id()
        if current is None or current == self._dev_id:
            return False
        logger.info("Default output device changed; reopening WASAPI loopback capture")
        return True

    def read(self, nframes: int = 512) -> array.array[float] | None:
        if self._stop_event.is_set() or self._capture is None:
            return None
        if self._default_device_changed():
            return None
        try:
            packet_frames = ctypes.c_uint32()
            get_next = _method(self._capture, 5, ctypes.POINTER(ctypes.c_uint32))
            get_next(ctypes.byref(packet_frames))
            if packet_frames.value == 0:
                if self._stop_event.wait(self._poll_sleep_s):
                    return None
                return array.array("f")

            data_ptr = ctypes.c_void_p()
            num_frames = ctypes.c_uint32()
            flags = ctypes.c_uint32()
            _method(
                self._capture,
                3,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.c_void_p,
                ctypes.c_void_p,
            )(ctypes.byref(data_ptr), ctypes.byref(num_frames), ctypes.byref(flags), None, None)
            try:
                count = int(num_frames.value)
                silent = bool(flags.value & AUDCLNT_BUFFERFLAGS_SILENT) or not data_ptr.value
                raw = b"" if silent else ctypes.string_at(data_ptr, count * self._mix_block_align)
            finally:
                _method(self._capture, 4, ctypes.c_uint32)(num_frames.value)

            samples, self._phase = mix_bytes_to_mono_resample(
                raw,
                count,
                self._mix_channels,
                self._mix_bits,
                self._mix_is_float,
                self._mix_rate,
                self.sample_rate,
                silent=silent,
                phase=self._phase,
            )
            return samples
        except OSError as e:
            logger.debug("WASAPI loopback read failed: %s", e)
            return None

    def stop(self) -> None:
        self._stop_event.set()
        if self._owner_tid is not None and threading.get_ident() == self._owner_tid:
            self._cleanup_com()

    def _cleanup_com(self) -> None:
        client, self._client = self._client, None
        capture, self._capture = self._capture, None
        dev, self._dev = self._dev, None
        if client is not None:
            try:
                _method(client, 11)()  # IAudioClient::Stop
            except OSError:
                pass
        enum, self._enum = self._enum, None
        self._dev_id = None
        _release(capture)
        _release(client)
        _release(dev)
        _release(enum)
        if self._com_init and self._ole32 is not None:
            try:
                self._ole32.CoUninitialize()
            except OSError:
                pass
            self._com_init = False
        self._owner_tid = None
