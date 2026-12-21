"""Safe local path handling, atomic PNG saving, and SSRF-guarded HTTPS image fetching."""

from __future__ import annotations

import array
import http.client
import ipaddress
import os
import select
import shutil
import socket
import ssl
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from . import imagefile as img
from . import sharecode as sc
from .imagefile import MAX_PNG_BYTES, ImageFileError

HTTPS_TIMEOUT_S = 10.0
_CLIP_LOCK = threading.Lock()
_CLIP_PROC: subprocess.Popen[bytes] | None = None
_WL_CLIP_SOCK: socket.socket | None = None


def resolve_local_path(raw: str) -> Path:
    """Convert a local filesystem path or ``file:`` URL into a ``Path``, rejecting UNC/device/remote paths."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("path is required")
    s = raw.strip()
    if "\x00" in s:
        raise ValueError("invalid path")
    if s.lower().startswith("file:"):
        parsed = urlsplit(s)
        netloc = (parsed.netloc or "").strip().lower()
        if netloc not in ("", "localhost"):
            raise ValueError("remote file URLs are not allowed")
        s = urllib.request.url2pathname(parsed.path)
        if not s:
            raise ValueError("empty file URL")
    # Block UNC paths (\\server\share, //server/share) and Windows device paths (\\.\, \\?\)
    if s.startswith("\\\\") or s.startswith("//"):
        raise ValueError("UNC and device paths are not allowed")
    return Path(s)


def save_png_atomic(dest_raw: str, png_bytes: bytes) -> Path:
    """Atomically write PNG bytes to ``dest_raw`` (.png only, no symlinks, regular file or new file)."""
    dest = resolve_local_path(dest_raw)
    if dest.suffix.lower() != ".png":
        raise ValueError("destination file must end with .png")
    if dest.is_symlink():
        raise ValueError("refusing to overwrite a symbolic link")
    try:
        st = os.lstat(dest)
    except FileNotFoundError:
        st = None
    except OSError as e:
        raise ValueError(f"cannot inspect destination: {e.strerror or e}") from None
    if st is not None:
        if stat.S_ISLNK(st.st_mode):
            raise ValueError("refusing to overwrite a symbolic link")
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("destination must be a regular file")
    parent = dest.parent
    if not parent.is_dir():
        raise ValueError(f"destination folder does not exist: {parent}")

    fd, tmp_name = tempfile.mkstemp(dir=parent, prefix=f".{dest.stem}-", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            fd = -1
            f.write(png_bytes)
            f.flush()
        os.replace(tmp, dest)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return dest


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that connects directly to a pre-validated IP while keeping SNI and cert verification."""

    def __init__(self, host: str, port: int, addr_info: tuple, timeout: float, context: ssl.SSLContext):
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._addr_info = addr_info

    def connect(self) -> None:
        family, socktype, proto, _canon, sockaddr = self._addr_info
        raw = socket.socket(family, socktype, proto)
        raw.settimeout(self.timeout)
        try:
            raw.connect(sockaddr)
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def resolve_global_addrs(host: str, port: int) -> list[tuple]:
    """Resolve ``host`` and verify EVERY returned IP is globally routable (SSRF guard)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise ImageFileError(f"could not resolve host {host!r}: {e}") from None
    if not infos:
        raise ImageFileError(f"could not resolve host {host!r}")
    for info in infos:
        ip_str = info[4][0]
        # Strip IPv6 zone id if present
        if "%" in ip_str:
            raise ImageFileError("link-local addresses are not allowed")
        ip = ipaddress.ip_address(ip_str)
        if not ip.is_global:
            raise ImageFileError("non-public image URLs are not allowed")
    return infos


def fetch_https_png(url: str, timeout_s: float = HTTPS_TIMEOUT_S) -> bytes:
    """Download a PNG from an ``https://`` URL: no redirects, global IPs only, <= 2 MB, bounded timeout."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("url is required")
    parsed = urlsplit(url.strip())
    if parsed.scheme.lower() != "https":
        raise ImageFileError("only https:// image URLs are allowed")
    if parsed.username or parsed.password:
        raise ImageFileError("credentials in URL are not allowed")
    host = parsed.hostname
    if not host:
        raise ImageFileError("invalid image URL")
    port = parsed.port or 443
    infos = resolve_global_addrs(host, port)

    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query

    ctx = ssl.create_default_context()
    last_err: Exception | None = None
    for info in infos:
        conn = _PinnedHTTPSConnection(host, port, info, timeout=timeout_s, context=ctx)
        try:
            conn.request("GET", target, headers={"User-Agent": "Lumitron"})
            resp = conn.getresponse()
            if 300 <= resp.status < 400:
                raise ImageFileError("redirects are not allowed for image URLs")
            if resp.status != 200:
                raise ImageFileError(f"could not download image (HTTP {resp.status})")
            clen = resp.getheader("Content-Length")
            if clen is not None:
                try:
                    if int(clen) > MAX_PNG_BYTES:
                        raise ImageFileError("image URL is too large (max 2 MB)")
                except ValueError:
                    pass
            buf = bytearray()
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > MAX_PNG_BYTES:
                    raise ImageFileError("image URL is too large (max 2 MB)")
            return bytes(buf)
        except ImageFileError:
            raise
        except (OSError, http.client.HTTPException, ssl.SSLError) as e:
            last_err = e
        finally:
            conn.close()
    raise ImageFileError(f"could not download image: {last_err}")


# --------------------------------------------------------------------------- clipboard


def _rgb_to_dib(w: int, h: int, rgb: bytes) -> bytes:
    """Build a 24-bit CF_DIB payload (40-byte BITMAPINFOHEADER + bottom-up 4-byte-aligned BGR rows)."""
    row_raw = w * 3
    pad = (4 - (row_raw % 4)) % 4
    stride = row_raw + pad
    img_size = stride * h
    header = struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, img_size, 0, 0, 0, 0)
    out = bytearray(40 + img_size)
    out[:40] = header
    pad_bytes = b"\x00" * pad
    dst = 40
    for y in range(h - 1, -1, -1):
        src = y * row_raw
        for x in range(w):
            o = src + x * 3
            out[dst] = rgb[o + 2]
            out[dst + 1] = rgb[o + 1]
            out[dst + 2] = rgb[o]
            dst += 3
        if pad:
            out[dst:dst + pad] = pad_bytes
            dst += pad
    return bytes(out)


def _copy_png_windows(png_bytes: bytes, rgb_info: tuple[int, int, bytes] | None = None) -> None:
    import ctypes
    from ctypes import wintypes

    GMEM_MOVEABLE = 0x0002
    CF_DIB = 8
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = (wintypes.HGLOBAL,)
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
    kernel32.GlobalFree.argtypes = (wintypes.HGLOBAL,)
    user32.OpenClipboard.argtypes = (wintypes.HWND,)
    user32.RegisterClipboardFormatW.argtypes = (wintypes.LPCWSTR,)
    user32.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
    user32.SetClipboardData.restype = wintypes.HANDLE

    def _put(fmt: int, data: bytes) -> None:
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not hmem:
            raise OSError("GlobalAlloc failed")
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            kernel32.GlobalFree(hmem)
            raise OSError("GlobalLock failed")
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(hmem)
        if not user32.SetClipboardData(fmt, hmem):
            kernel32.GlobalFree(hmem)
            raise OSError(f"SetClipboardData failed ({ctypes.get_last_error()})")

    if not user32.OpenClipboard(None):
        raise OSError(f"OpenClipboard failed ({ctypes.get_last_error()})")
    try:
        user32.EmptyClipboard()
        cf_png = user32.RegisterClipboardFormatW("PNG")
        if cf_png:
            _put(cf_png, png_bytes)
        if rgb_info is not None:
            _put(CF_DIB, _rgb_to_dib(*rgb_info))
    finally:
        user32.CloseClipboard()


def stop_clipboard_helper() -> None:
    """Stop any background Linux clipboard helper (Wayland socket or Qt process) owned by this process."""
    global _CLIP_PROC, _WL_CLIP_SOCK
    with _CLIP_LOCK:
        proc, _CLIP_PROC = _CLIP_PROC, None
        wsock, _WL_CLIP_SOCK = _WL_CLIP_SOCK, None
    if wsock is not None:
        try:
            wsock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            wsock.close()
        except OSError:
            pass
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass


def _wl_msg(oid: int, op: int, payload: bytes = b"") -> bytes:
    return struct.pack("<II", oid, ((8 + len(payload)) << 16) | op) + payload


def _wl_str(s: str) -> bytes:
    b = s.encode("utf-8") + b"\x00"
    pad = (4 - (len(b) % 4)) % 4
    return struct.pack("<I", len(b)) + b + b"\x00" * pad


def _write_all_and_close(fd: int, data: bytes) -> None:
    try:
        view = memoryview(data)
        while view:
            n = os.write(fd, view)
            if n <= 0:
                break
            view = view[n:]
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _copy_png_wayland_native(png_bytes: bytes) -> bool:
    """Set Wayland clipboard directly via ext_data_control_manager_v1 / zwlr_data_control_manager_v1 (stdlib only).
    Works without window focus and without wl-copy. Returns False if unavailable."""
    display = os.environ.get("WAYLAND_DISPLAY", "").strip()
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if not display or not runtime:
        return False
    sock_path = display if os.path.isabs(display) else os.path.join(runtime, display)
    if not os.path.exists(sock_path):
        return False

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(2.0)
    try:
        sock.connect(sock_path)
        # wl_display(1).get_registry(2) + wl_display(1).sync(3)
        sock.sendall(_wl_msg(1, 1, struct.pack("<I", 2)) + _wl_msg(1, 0, struct.pack("<I", 3)))
        buf = b""
        globals_map: dict[str, tuple[int, int]] = {}
        done = False
        while not done:
            chunk = sock.recv(4096)
            if not chunk:
                sock.close()
                return False
            buf += chunk
            while len(buf) >= 8:
                oid, word = struct.unpack_from("<II", buf, 0)
                size, op = word >> 16, word & 0xFFFF
                if len(buf) < size:
                    break
                msg, buf = buf[8:size], buf[size:]
                if oid == 2 and op == 0:  # wl_registry.global
                    name, slen = struct.unpack_from("<II", msg, 0)
                    iface = msg[8:8 + slen - 1].decode("utf-8", errors="ignore")
                    ver = struct.unpack_from("<I", msg, 8 + ((slen + 3) & ~3))[0]
                    globals_map[iface] = (name, ver)
                elif oid == 3 and op == 0:  # wl_callback.done
                    done = True

        seat_info = globals_map.get("wl_seat")
        mgr_iface = next(
            (n for n in ("ext_data_control_manager_v1", "zwlr_data_control_manager_v1") if n in globals_map),
            None,
        )
        if seat_info is None or mgr_iface is None:
            sock.close()
            return False

        seat_name, _ = seat_info
        mgr_name, _ = globals_map[mgr_iface]
        # Bind wl_seat -> 4, data_control_manager -> 5; create_data_source -> 6; offer image/png;
        # get_data_device -> 7; set_selection(6); sync(8)
        sock.sendall(
            _wl_msg(2, 0, struct.pack("<I", seat_name) + _wl_str("wl_seat") + struct.pack("<II", 1, 4))
            + _wl_msg(2, 0, struct.pack("<I", mgr_name) + _wl_str(mgr_iface) + struct.pack("<II", 1, 5))
            + _wl_msg(5, 0, struct.pack("<I", 6))
            + _wl_msg(6, 0, _wl_str("image/png"))
            + _wl_msg(5, 1, struct.pack("<II", 7, 4))
            + _wl_msg(7, 0, struct.pack("<I", 6))
            + _wl_msg(1, 0, struct.pack("<I", 8))
        )
    except OSError:
        sock.close()
        return False

    stop_clipboard_helper()
    with _CLIP_LOCK:
        global _WL_CLIP_SOCK
        _WL_CLIP_SOCK = sock

    def _serve() -> None:
        nonlocal buf
        fds: list[int] = []
        sock.settimeout(None)
        try:
            while True:
                data, ancdata, _flags, _addr = sock.recvmsg(4096, socket.CMSG_SPACE(16 * 4))
                if not data:
                    break
                for cmsg_level, cmsg_type, cmsg_data in ancdata:
                    if cmsg_level == socket.SOL_SOCKET and cmsg_type == socket.SCM_RIGHTS:
                        arr = array.array("i")
                        arr.frombytes(cmsg_data[:len(cmsg_data) - (len(cmsg_data) % arr.itemsize)])
                        fds.extend(arr)
                buf += data
                while len(buf) >= 8:
                    oid, word = struct.unpack_from("<II", buf, 0)
                    size, op = word >> 16, word & 0xFFFF
                    if len(buf) < size:
                        break
                    msg, buf = buf[8:size], buf[size:]
                    if oid == 6 and op == 0:  # source.send(mime_type, fd)
                        if fds:
                            fd = fds.pop(0)
                            threading.Thread(
                                target=_write_all_and_close, args=(fd, png_bytes),
                                name="lumitron-wl-clip-write", daemon=True,
                            ).start()
                    elif oid == 6 and op == 1:  # source.cancelled
                        return
                    elif oid == 7 and op == 0 and len(msg) >= 4:  # device.data_offer(offer_id)
                        offer_id = struct.unpack_from("<I", msg, 0)[0]
                        try:
                            sock.sendall(_wl_msg(offer_id, 1))  # offer.destroy()
                        except OSError:
                            return
                    elif oid == 1 and op == 0:  # wl_display.error
                        return
        except OSError:
            pass
        finally:
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                sock.close()
            except OSError:
                pass
            with _CLIP_LOCK:
                global _WL_CLIP_SOCK
                if _WL_CLIP_SOCK is sock:
                    _WL_CLIP_SOCK = None

    threading.Thread(target=_serve, name="lumitron-wl-clipboard", daemon=True).start()
    return True


def copy_png_to_clipboard(png_bytes: bytes, rgb_info: tuple[int, int, bytes] | None = None) -> None:
    """Copy a PNG image to the system clipboard (preserves exact PNG bytes / metadata where supported)."""
    if sys.platform == "win32":
        _copy_png_windows(png_bytes, rgb_info=rgb_info)
        return
    if os.environ.get("WAYLAND_DISPLAY"):
        if shutil.which("wl-copy"):
            subprocess.run(
                ["wl-copy", "--type", "image/png"],
                input=png_bytes,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5.0,
                check=True,
            )
            return
        if _copy_png_wayland_native(png_bytes):
            return
    if os.environ.get("DISPLAY") and shutil.which("xclip"):
        subprocess.run(
            ["xclip", "-selection", "clipboard", "-t", "image/png", "-i"],
            input=png_bytes,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            check=True,
        )
        return
    # Fallback on X11 without xclip: tiny PySide6 clipboard helper process
    from . import ui

    py = ui.pyside_python()
    if py is None:
        raise RuntimeError("no clipboard tool available (install wl-copy, xclip, or PySide6)")
    stop_clipboard_helper()
    env = dict(os.environ)
    if os.environ.get("DISPLAY"):
        env["QT_QPA_PLATFORM"] = "xcb"
    proc = subprocess.Popen(
        [py, "-c", _QT_CLIPBOARD_SCRIPT],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(png_bytes)
        proc.stdin.close()
        line = proc.stdout.readline().decode("utf-8", errors="ignore").strip()
    except Exception:
        proc.kill()
        raise
    if line != "OK":
        err = proc.stderr.read().decode("utf-8", errors="ignore").strip() if proc.stderr else ""
        proc.kill()
        raise RuntimeError(f"clipboard copy failed: {err or line or 'helper exited'}")
    with _CLIP_LOCK:
        global _CLIP_PROC
        _CLIP_PROC = proc


def _dib_to_png(dib: bytes) -> bytes:
    """Convert an uncompressed 24-bit or 32-bit Windows CF_DIB payload into an 8-bit RGB PNG."""
    if len(dib) < 40:
        raise ImageFileError("clipboard bitmap is truncated")
    hdr_size, w, h_signed, planes, bpp, comp = struct.unpack_from("<IiiHHI", dib, 0)
    if hdr_size < 40 or planes != 1 or comp not in (0, 3) or bpp not in (24, 32):
        raise ImageFileError("unsupported clipboard bitmap format")
    top_down = h_signed < 0
    h = abs(h_signed)
    if not (1 <= w <= img.MAX_PNG_DIM and 1 <= h <= img.MAX_PNG_DIM) or w * h > img.MAX_PNG_PIXELS:
        raise ImageFileError(f"clipboard bitmap is {w}x{h} (too large)")
    pixel_off = hdr_size + (12 if comp == 3 and hdr_size == 40 else 0)
    bpp_bytes = bpp // 8
    stride = ((w * bpp_bytes) + 3) & ~3
    if pixel_off + stride * h > len(dib):
        raise ImageFileError("clipboard bitmap data is truncated")
    out = bytearray(w * h * 3)
    dst = 0
    ys = range(h) if top_down else range(h - 1, -1, -1)
    for y in ys:
        row = pixel_off + y * stride
        for x in range(w):
            o = row + x * bpp_bytes
            b, g, r = dib[o], dib[o + 1], dib[o + 2]
            if bpp == 32:
                a = dib[o + 3]
                if a == 0:
                    r = g = b = 0
                elif a != 255:
                    r = (r * a + 127) // 255
                    g = (g * a + 127) // 255
                    b = (b * a + 127) // 255
            out[dst], out[dst + 1], out[dst + 2] = r, g, b
            dst += 3
    return img.write_png(w, h, bytes(out))


def _is_share_code_or_link(text: str) -> bool:
    """True if ``text`` is a valid format-1 share code or a /p# or lumitron://p/ link."""
    try:
        sc.decode(text)
        return True
    except sc.ShareCodeError:
        pass
    if not isinstance(text, str) or len(text) > sc.MAX_INPUT_CHARS:
        return False
    s = text
    for ch in sc.WHITESPACE:
        s = s.replace(ch, "")
    low = s[:16].lower()
    if low.startswith("http://") or low.startswith("https://"):
        rest = s[s.index("://") + 3:]
        hash_at = rest.find("#")
        if hash_at >= 0:
            before = rest[:hash_at]
            q = before.find("?")
            hostpath = before if q < 0 else before[:q]
            slash = hostpath.find("/")
            host = hostpath if slash < 0 else hostpath[:slash]
            path = "" if slash < 0 else hostpath[slash:]
            return bool(host and sc._is_preview_path(path))
    return low.startswith(sc.APP_PREFIX)


def _parse_uri_or_url_text(text: str) -> tuple[str, str] | None:
    if _is_share_code_or_link(text):
        return "share", text
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if _is_share_code_or_link(s):
            return "share", s
        low = s.lower()
        if low.startswith("file:"):
            return "path", s
        if low.startswith("https://"):
            return "url", s
    return None


def _read_clipboard_windows() -> tuple[str, bytes | str]:
    import ctypes
    from ctypes import wintypes

    CF_DIB = 8
    CF_UNICODETEXT = 13
    CF_HDROP = 15
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    user32.OpenClipboard.argtypes = (wintypes.HWND,)
    user32.RegisterClipboardFormatW.argtypes = (wintypes.LPCWSTR,)
    user32.IsClipboardFormatAvailable.argtypes = (wintypes.UINT,)
    user32.GetClipboardData.argtypes = (wintypes.UINT,)
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = (wintypes.HGLOBAL,)
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
    kernel32.GlobalSize.argtypes = (wintypes.HGLOBAL,)
    kernel32.GlobalSize.restype = ctypes.c_size_t
    shell32.DragQueryFileW.argtypes = (wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT)
    shell32.DragQueryFileW.restype = wintypes.UINT

    def _read_fmt(fmt: int) -> bytes | None:
        if not user32.IsClipboardFormatAvailable(fmt):
            return None
        h = user32.GetClipboardData(fmt)
        if not h:
            return None
        size = kernel32.GlobalSize(h)
        if size <= 0 or size > MAX_PNG_BYTES + 4096:
            return None
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            return None
        try:
            return ctypes.string_at(ptr, size)
        finally:
            kernel32.GlobalUnlock(h)

    if not user32.OpenClipboard(None):
        raise ImageFileError("could not open clipboard")
    try:
        cf_png = user32.RegisterClipboardFormatW("PNG")
        if cf_png:
            png = _read_fmt(cf_png)
            if png:
                return "png", png
        dib = _read_fmt(CF_DIB)
        if dib:
            return "png", _dib_to_png(dib)
        if user32.IsClipboardFormatAvailable(CF_HDROP):
            hdrop = user32.GetClipboardData(CF_HDROP)
            if hdrop and shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0) > 0:
                nchars = shell32.DragQueryFileW(hdrop, 0, None, 0)
                if 0 < nchars < 4096:
                    buf = ctypes.create_unicode_buffer(nchars + 1)
                    shell32.DragQueryFileW(hdrop, 0, buf, nchars + 1)
                    if buf.value:
                        return "path", buf.value
        raw_txt = _read_fmt(CF_UNICODETEXT)
        if raw_txt:
            text = raw_txt.decode("utf-16-le", errors="ignore").split("\x00", 1)[0]
            parsed = _parse_uri_or_url_text(text)
            if parsed is not None:
                return parsed
    finally:
        user32.CloseClipboard()
    raise ImageFileError("clipboard has no image")


def _read_clipboard_wayland_native() -> tuple[str, bytes | str] | None:
    """Read image/png (or file/https URI) from Wayland clipboard via ext/zwlr_data_control_manager_v1."""
    display = os.environ.get("WAYLAND_DISPLAY", "").strip()
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if not display or not runtime:
        return None
    sock_path = display if os.path.isabs(display) else os.path.join(runtime, display)
    if not os.path.exists(sock_path):
        return None

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(2.0)
    try:
        sock.connect(sock_path)
        sock.sendall(_wl_msg(1, 1, struct.pack("<I", 2)) + _wl_msg(1, 0, struct.pack("<I", 3)))
        buf = b""
        globals_map: dict[str, int] = {}
        done = False
        while not done:
            chunk = sock.recv(4096)
            if not chunk:
                return None
            buf += chunk
            while len(buf) >= 8:
                oid, word = struct.unpack_from("<II", buf, 0)
                size, op = word >> 16, word & 0xFFFF
                if len(buf) < size:
                    break
                msg, buf = buf[8:size], buf[size:]
                if oid == 2 and op == 0:
                    name, slen = struct.unpack_from("<II", msg, 0)
                    globals_map[msg[8:8 + slen - 1].decode("utf-8", errors="ignore")] = name
                elif oid == 3 and op == 0:
                    done = True

        seat_name = globals_map.get("wl_seat")
        mgr_iface = next(
            (n for n in ("ext_data_control_manager_v1", "zwlr_data_control_manager_v1") if n in globals_map),
            None,
        )
        if seat_name is None or mgr_iface is None:
            return None

        sock.sendall(
            _wl_msg(2, 0, struct.pack("<I", seat_name) + _wl_str("wl_seat") + struct.pack("<II", 1, 4))
            + _wl_msg(2, 0, struct.pack("<I", globals_map[mgr_iface]) + _wl_str(mgr_iface) + struct.pack("<II", 1, 5))
            + _wl_msg(5, 1, struct.pack("<II", 6, 4))
            + _wl_msg(1, 0, struct.pack("<I", 7))
        )
        offers: dict[int, list[str]] = {}
        sel_offer: int | None = None
        done = False
        while not done:
            chunk = sock.recv(4096)
            if not chunk:
                return None
            buf += chunk
            while len(buf) >= 8:
                oid, word = struct.unpack_from("<II", buf, 0)
                size, op = word >> 16, word & 0xFFFF
                if len(buf) < size:
                    break
                msg, buf = buf[8:size], buf[size:]
                if oid == 6 and op == 0 and len(msg) >= 4:
                    offers[struct.unpack_from("<I", msg, 0)[0]] = []
                elif oid in offers and op == 0 and len(msg) >= 4:
                    slen = struct.unpack_from("<I", msg, 0)[0]
                    offers[oid].append(msg[4:4 + slen - 1].decode("utf-8", errors="ignore"))
                elif oid == 6 and op == 1 and len(msg) >= 4:
                    sel_offer = struct.unpack_from("<I", msg, 0)[0]
                elif oid == 7 and op == 0:
                    done = True

        if not sel_offer or sel_offer not in offers:
            raise ImageFileError("clipboard has no image")
        mimes = offers[sel_offer]

        def _recv_mime(mime: str, limit: int) -> bytes:
            rfd, wfd = os.pipe()
            try:
                sock.sendmsg(
                    [_wl_msg(sel_offer, 0, _wl_str(mime))],
                    [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [wfd]))],
                )
            finally:
                os.close(wfd)
            out = bytearray()
            try:
                while select.select([rfd], [], [], 2.0)[0]:
                    part = os.read(rfd, 65536)
                    if not part:
                        break
                    out += part
                    if len(out) > limit:
                        raise ImageFileError("clipboard image is too large (max 2 MB)")
            finally:
                os.close(rfd)
            return bytes(out)

        if "image/png" in mimes:
            data = _recv_mime("image/png", MAX_PNG_BYTES)
            if data:
                return "png", data
        for uri_mime in ("text/uri-list", "text/plain;charset=utf-8", "text/plain", "UTF8_STRING"):
            if uri_mime in mimes:
                raw = _recv_mime(uri_mime, 65536)
                parsed = _parse_uri_or_url_text(raw.decode("utf-8", errors="ignore"))
                if parsed is not None:
                    return parsed
        raise ImageFileError("clipboard has no image")
    except ImageFileError:
        raise
    except OSError:
        return None
    finally:
        sock.close()


def _read_clipboard_text_cmds(cmds: list[list[str]]) -> tuple[str, str] | None:
    for cmd in cmds:
        r = subprocess.run(cmd, capture_output=True, timeout=3.0)
        if r.returncode == 0 and r.stdout and len(r.stdout) <= 65536:
            parsed = _parse_uri_or_url_text(r.stdout.decode("utf-8", errors="ignore"))
            if parsed is not None:
                return parsed
    return None


def read_clipboard_image() -> tuple[str, bytes | str]:
    """Read an image PNG, file path, https:// URL, or Lumitron share code from the system clipboard."""
    if sys.platform == "win32":
        return _read_clipboard_windows()
    if os.environ.get("WAYLAND_DISPLAY"):
        res = _read_clipboard_wayland_native()
        if res is not None:
            return res
        if shutil.which("wl-paste"):
            r = subprocess.run(["wl-paste", "--type", "image/png"], capture_output=True, timeout=3.0)
            if r.returncode == 0 and r.stdout:
                return "png", r.stdout
            res = _read_clipboard_text_cmds([
                ["wl-paste", "--type", "text/uri-list"],
                ["wl-paste", "--no-newline"],
            ])
            if res is not None:
                return res
    if os.environ.get("DISPLAY"):
        if shutil.which("xclip"):
            r = subprocess.run(["xclip", "-selection", "clipboard", "-t", "image/png", "-o"], capture_output=True, timeout=3.0)
            if r.returncode == 0 and r.stdout:
                return "png", r.stdout
            res = _read_clipboard_text_cmds([
                ["xclip", "-selection", "clipboard", "-t", "text/uri-list", "-o"],
                ["xclip", "-selection", "clipboard", "-t", "UTF8_STRING", "-o"],
                ["xclip", "-selection", "clipboard", "-o"],
            ])
            if res is not None:
                return res
        elif shutil.which("xsel"):
            res = _read_clipboard_text_cmds([["xsel", "--clipboard", "--output"]])
            if res is not None:
                return res
    if sys.platform == "darwin" and shutil.which("pbpaste"):
        res = _read_clipboard_text_cmds([["pbpaste"]])
        if res is not None:
            return res
    raise ImageFileError("clipboard has no image")


_QT_CLIPBOARD_SCRIPT = """
import sys
from PySide6.QtCore import QByteArray, QMimeData, QTimer
from PySide6.QtGui import QClipboard, QGuiApplication, QImage
data = sys.stdin.buffer.read()
if not data:
    sys.exit(1)
app = QGuiApplication(["lumitron-clipboard"])
mime = QMimeData()
mime.setData("image/png", QByteArray(data))
img = QImage.fromData(data, "PNG")
if not img.isNull():
    mime.setImageData(img)
cb = app.clipboard()
cb.setMimeData(mime, QClipboard.Mode.Clipboard)
cb.changed.connect(lambda mode: app.quit() if mode == QClipboard.Mode.Clipboard and not cb.ownsClipboard() else None)
sys.stdout.write("OK\\n")
sys.stdout.flush()
QTimer.singleShot(300_000, app.quit)
sys.exit(app.exec())
"""
