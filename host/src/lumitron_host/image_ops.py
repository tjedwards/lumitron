"""Safe local path handling, atomic PNG saving, and SSRF-guarded HTTPS image fetching."""

from __future__ import annotations

import http.client
import ipaddress
import os
import socket
import ssl
import stat
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from .imagefile import MAX_PNG_BYTES, ImageFileError

HTTPS_TIMEOUT_S = 10.0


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
