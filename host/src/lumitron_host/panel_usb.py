"""USB serial access to a Lumitron panel through MicroPython's raw REPL (mpremote-style, no esptool).

Used by ``lumitron setup`` / the Manager's "Set up panel" (panel_setup.py) and by the dev tool
firmware/tools/provision.py. Linux (/dev/ttyACM*) and Windows (COMn) alike, via pyserial, which is
imported lazily so the rest of the app never needs it.

Session shape: open the port, Ctrl-C the running app (the frozen main.py catches KeyboardInterrupt,
disarms the watchdog and returns to the REPL), enter the raw REPL **without** a soft reset, run small
snippets, and finally ``machine.reset()`` so the panel is never left halted at the prompt.

Secrets: snippets can carry the Wi-Fi password and the LAN token (base64-encoded inside the code).
Nothing here logs code, snippet output or device.json contents; logs name the step only.
"""

from __future__ import annotations

import base64
import binascii
import errno
import hashlib
import json
import logging
import sys
import time
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

ESPRESSIF_VID = 0x303A           # MicroPython on the ESP32-S3's native USB: 303a:4001
BAUD = 115200
RAW_BANNER = b"raw REPL; CTRL-B to exit\r\n>"
DEVICE_JSON = "/device.json"
CHUNK = 256                      # plain raw mode: bytes per write (no flow control there)
B64_LINE = 600                   # raw bytes per a2b_base64 call when writing a file
WRITE_PIECE = 6000               # raw bytes per snippet when writing a file (the board compiles each snippet in RAM)


class PanelUsbError(Exception):
    """A USB/REPL problem worth showing to the user as is."""


class RemoteError(PanelUsbError):
    """The snippet raised on the board (the message is the last traceback line)."""


@dataclass
class PortInfo:
    device: str            # /dev/ttyACM0, COM5
    description: str
    vid: int | None
    pid: int | None
    serial_number: str | None

    @property
    def espressif(self) -> bool:
        return self.vid == ESPRESSIF_VID

    def to_dict(self) -> dict[str, Any]:
        return {"device": self.device, "description": self.description, "espressif": self.espressif,
                "vid": self.vid, "pid": self.pid}


def _serial() -> Any:
    try:
        import serial  # type: ignore[import-untyped]
        import serial.tools.list_ports  # type: ignore[import-untyped]  # noqa: F401
    except ImportError as e:
        raise PanelUsbError("USB setup needs pyserial (pip install pyserial)") from e
    return serial


def find_ports() -> list[PortInfo]:
    """USB serial ports, Espressif boards first (then by name). Never raises for a missing pyserial: []."""
    try:
        serial = _serial()
    except PanelUsbError:
        return []
    out = [PortInfo(p.device, p.description or "", p.vid, p.pid, p.serial_number)
           for p in serial.tools.list_ports.comports() if p.vid is not None]  # USB only: no /dev/ttyS*
    return sorted(out, key=lambda p: (not p.espressif, _port_sort_key(p.device)))


def _port_sort_key(name: str) -> tuple[str, int]:
    head = name.rstrip("0123456789")
    tail = name[len(head):]
    return (head, int(tail) if tail else -1)


def pick_port(ports: list[PortInfo]) -> PortInfo | None:
    """The one Espressif port, or None when there are zero or several (ask the user)."""
    esp = [p for p in ports if p.espressif]
    return esp[0] if len(esp) == 1 else None


_RETRY_ERRNOS = frozenset((errno.ENOENT, errno.EBUSY, errno.EAGAIN))
_RETRY_WINERRORS = frozenset((2, 5))  # ERROR_FILE_NOT_FOUND, ERROR_ACCESS_DENIED


def _iter_exc_chain(e: BaseException):
    cur: BaseException | None = e
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        cur = cur.__cause__ or cur.__context__


def _retryable_open_error(e: BaseException) -> bool:
    for cur in _iter_exc_chain(e):
        if getattr(cur, "errno", None) in _RETRY_ERRNOS:
            return True
        if getattr(cur, "winerror", None) in _RETRY_WINERRORS:
            return True
    text = str(e)
    return "No such file" in text or "cannot find" in text


def _busy_port_hint(port: str) -> str:
    if sys.platform == "win32":
        return (f"{port} is in use: another program may be using the panel's port — "
                "close it or unplug and replug, then retry")
    return f"{port} is in use by another program (Thonny, mpremote, a serial monitor?): close it and retry"


def open_error_hint(port: str, e: BaseException) -> str:
    text = str(e)
    busy = (any(getattr(c, "errno", None) == errno.EBUSY or getattr(c, "winerror", None) == 5
                for c in _iter_exc_chain(e))
            or "busy" in text.lower() or "Access is denied" in text)
    if busy:
        return _busy_port_hint(port)
    if isinstance(e, PermissionError) or "Permission denied" in text or "errno 13" in text.lower():
        if sys.platform == "win32":
            return _busy_port_hint(port)
        return (f"no permission to open {port}: add yourself to the serial group "
                "(`sudo usermod -aG dialout $USER`, or `uucp` on Arch), log out and back in")
    return f"cannot open {port}: {text}"


def _last_line(out: str) -> str:
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class RawRepl:
    """One raw-REPL session on a serial port. ``transport`` (tests) replaces pyserial's Serial."""

    def __init__(self, port: str, transport: Any = None, timeout: float = 10.0):
        self.port = port
        self.timeout = timeout
        if transport is None:
            serial = _serial()
            end = time.monotonic() + 8.0  # a panel that was just reset re-enumerates for a few seconds
            while True:
                try:
                    transport = serial.Serial(port, BAUD, timeout=0.05, write_timeout=5)
                    break
                except (OSError, serial.SerialException) as e:
                    if not _retryable_open_error(e) or time.monotonic() > end:
                        raise PanelUsbError(open_error_hint(port, e)) from e
                    time.sleep(0.5)
        self.ser = transport
        self.in_raw = False

    # --- low level ---------------------------------------------------------------------------
    def _write(self, data: bytes) -> None:
        try:
            self.ser.write(data)
        except Exception as e:  # SerialException/OSError: unplugged
            raise PanelUsbError(f"write to {self.port} failed: {e}") from e

    def _read(self, n: int = 1) -> bytes:
        try:
            return self.ser.read(n) or b""
        except Exception as e:
            raise PanelUsbError(f"read from {self.port} failed: {e}") from e

    def _in_waiting(self) -> int:
        try:
            return int(self.ser.in_waiting)
        except Exception as e:
            raise PanelUsbError(f"read from {self.port} failed: {e}") from e

    def _drain(self, quiet_s: float = 0.15, max_s: float = 2.0) -> bytes:
        """Read until the line is quiet for quiet_s (bounded by max_s)."""
        got = bytearray()
        end = time.monotonic() + max_s
        last = time.monotonic()
        while time.monotonic() < end:
            b = self._read(256)
            if b:
                got += b
                last = time.monotonic()
            elif time.monotonic() - last >= quiet_s:
                break
        return bytes(got)

    def _read_until(self, marker: bytes, timeout: float) -> bytes:
        buf = bytearray()
        end = time.monotonic() + timeout
        while not buf.endswith(marker):
            if time.monotonic() > end:
                raise PanelUsbError(f"timed out waiting for the panel on {self.port}")
            b = self._read(1)
            if b:
                buf += b
        return bytes(buf[: -len(marker)])

    # --- session ---------------------------------------------------------------------------------
    def enter(self, attempts: int = 6) -> None:
        """Interrupt whatever runs and enter the raw REPL (no soft reset)."""
        for _ in range(attempts):
            self._write(b"\r\x03")
            time.sleep(0.1)
            self._write(b"\x03")
            self._drain(quiet_s=0.3, max_s=3.0)   # the app unwinding prints a few lines
            self._write(b"\r\x01")
            try:
                self._read_until(RAW_BANNER, 2.0)
            except PanelUsbError:
                continue
            self._drain(quiet_s=0.05, max_s=0.3)  # a stray prompt
            self.in_raw = True
            logger.debug("raw REPL on %s", self.port)
            return
        if sys.platform == "win32":
            raise PanelUsbError(f"no MicroPython REPL on {self.port} (is it a Lumitron panel? another program "
                                "may be using the port — close it or unplug and replug)")
        raise PanelUsbError(f"no MicroPython REPL on {self.port} (is it a Lumitron panel? another program "
                            "using the port, e.g. Thonny or mpremote?)")

    def _send_code(self, code: bytes) -> None:
        self._write(b"\x05A\x01")                    # raw-paste request
        ack = self._read_exact(2, 2.0)
        if ack == b"R\x01":                          # flow-controlled by the board's window
            window = int.from_bytes(self._read_exact(2, 2.0), "little")
            remaining = window
            i = 0
            while i < len(code):
                while remaining == 0 or self._in_waiting():
                    c = self._read_exact(1, self.timeout)
                    if c == b"\x01":
                        remaining += window
                    elif c == b"\x04":
                        self._write(b"\x04")
                        raise PanelUsbError("the panel aborted the upload")
                    else:
                        raise PanelUsbError("unexpected byte from the panel during upload")
                n = min(remaining, len(code) - i)
                self._write(code[i:i + n])
                i += n
                remaining -= n
            self._write(b"\x04")
            self._read_until(b"\x04", self.timeout)   # the board's end-of-data ack
            return
        if ack != b"R\x00":                           # not understood: it echoes the raw banner
            if not (ack + self._drain(0.1, 1.0)).endswith(RAW_BANNER[-25:]):
                raise PanelUsbError("the panel's REPL did not answer as expected")
        for i in range(0, len(code), CHUNK):
            self._write(code[i:i + CHUNK])
            time.sleep(0.01)
        self._write(b"\x04")
        if self._read_exact(2, self.timeout) != b"OK":
            raise PanelUsbError("the panel did not accept the command")

    def _read_exact(self, n: int, timeout: float) -> bytes:
        buf = bytearray()
        end = time.monotonic() + timeout
        while len(buf) < n:
            if time.monotonic() > end:
                raise PanelUsbError(f"timed out waiting for the panel on {self.port}")
            buf += self._read(n - len(buf))
        return bytes(buf)

    def exec(self, code: str, label: str = "command", timeout: float | None = None) -> str:
        """Run code; return its stdout. RemoteError if it raised. Never logs code or output."""
        if not self.in_raw:
            self.enter()
        logger.debug("panel exec: %s", label)
        self._send_code(code.encode("utf-8"))
        t = self.timeout if timeout is None else timeout
        out = self._read_until(b"\x04", t)
        err = self._read_until(b"\x04", t)
        self._read_until(b">", t)
        if err:
            lines = err.decode("utf-8", "replace").strip().splitlines()
            raise RemoteError(f"{label} failed on the panel: {lines[-1] if lines else 'error'}")
        return out.decode("utf-8", "replace")

    def exec_json(self, code: str, label: str, timeout: float | None = None) -> Any:
        out = self.exec(code, label, timeout).strip().splitlines()
        try:
            return json.loads(out[-1])
        except (IndexError, ValueError) as e:
            raise PanelUsbError(f"{label}: unexpected reply from the panel") from e

    def reset(self) -> None:
        """machine.reset() without waiting (USB drops and re-enumerates), then close the port."""
        try:
            if self.in_raw:  # a one-shot timer, so the exec returns and the port closes before USB detaches
                self.exec(RESET_CODE, "reset", timeout=3)
        except PanelUsbError:
            pass
        finally:
            self.in_raw = False  # nothing to leave: the board is rebooting
            self.close()

    def close(self) -> None:
        try:
            if self.in_raw:
                self._write(b"\x02")  # back to the friendly REPL
        except PanelUsbError:
            pass
        try:
            self.ser.close()
        except Exception:
            pass
        self.in_raw = False

    def __enter__(self) -> RawRepl:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# --- snippets ------------------------------------------------------------------------------------
RESET_CODE = """
import machine
machine.Timer(0).init(mode=machine.Timer.ONE_SHOT, period=300, callback=lambda t: machine.reset())
"""

BOOTLOADER_CODE = """
import machine
if not hasattr(machine, 'bootloader'):
    raise RuntimeError('no machine.bootloader')
machine.Timer(0).init(mode=machine.Timer.ONE_SHOT, period=300, callback=lambda t: machine.bootloader())
"""

# "Roll back panel" over USB: what the BOOT button does at power-on (slotboot.boot, protocol/OTA.md section 5),
# without opening the box: previous slot active, never on trial, automatic installs held until a manual update.
ROLLBACK_CODE = r"""
import json, slotboot
def _v(s):
    m = slotboot.slot_manifest(s) if s else None
    return m.get('version') if m else None
st = slotboot.load_state()
if st is None:
    print(json.dumps({'ok': False, 'problem': 'this panel has no update slots (older firmware)'}))
else:
    cur = _v(st['active'])
    if st['prev'] and slotboot.slot_manifest(st['prev']) is not None:
        slotboot.rollback(st, 'recovery')
        done = True
    else:
        st['event'] = {'kind': 'recovery', 'version': None}
        done = False
    st['trials_left'] = None
    st['hold'] = True
    slotboot.write_state(st)
    print(json.dumps({'ok': True, 'rolled_back': done, 'from': cur, 'to': _v(st['active']),
                      'hold': True}))
"""

INFO_CODE = r"""
import os, sys, json, binascii
def _j(p):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return None
st = _j('/slot.json')
slot = st.get('active') if isinstance(st, dict) and st.get('active') in ('a', 'b') else None
ver = None
if slot:
    m = _j('/slot_%s/manifest.json' % slot)
    if isinstance(m, dict) and isinstance(m.get('manifest'), dict):
        ver = m['manifest'].get('version')
d = _j('/device.json')
d = d if isinstance(d, dict) else {}
if slot and '/slot_' + slot not in sys.path:   # Ctrl-C during boot.py's BOOT window
    sys.path.insert(0, '/slot_' + slot)
try:
    import devices
    sup = 'wifi' in devices.DEVICE_KEYS
except Exception:
    sup = False
try:
    import local_secrets as ls
except Exception:
    ls = None
w = d.get('wifi') if isinstance(d.get('wifi'), dict) else None
ssid = w.get('ssid') if w else getattr(ls, 'WIFI_SSID', '')
nets = d.get('networks') if isinstance(d.get('networks'), list) else []
nets = [n.get('ssid') for n in nets if isinstance(n, dict) and isinstance(n.get('ssid'), str)]  # names only
try:
    import machine
    did = binascii.hexlify(machine.unique_id()).decode()
except Exception:
    did = None
rc = None
try:
    _c = machine.reset_cause()
    rc = 'unknown'
    for _n in ('PWRON_RESET', 'HARD_RESET', 'WDT_RESET', 'DEEPSLEEP_RESET', 'SOFT_RESET', 'BROWN_OUT_RESET'):
        if getattr(machine, _n, None) == _c:
            rc = _n[:-6].lower()
            break
except Exception:
    pass
try:
    import time
    up = time.ticks_ms()
except Exception:
    up = None
pw = d.get('power') if isinstance(d.get('power'), dict) else None
sense = None
try:   # live Molex sense reading (the app is stopped, so the pin is free): the configured pin, else GP4
    _sp = pw.get('sense_pin') if pw and isinstance(pw.get('sense_pin'), int) else 4
    sense = {'pin': _sp, 'high': bool(machine.Pin(_sp, machine.Pin.IN).value()),
             'configured': bool(pw and pw.get('sense_pin') is not None)}
except Exception:
    pass
wc = False
wip = ''
try:
    import network
    _w = network.WLAN(network.STA_IF)
    if _w.active() and _w.isconnected():
        wc = True
        wip = _w.ifconfig()[0]
except Exception:
    pass
s = os.statvfs('/')
print(json.dumps({'device_id': did, 'micropython': '.'.join(str(x) for x in sys.implementation.version[:3]),
    'build': getattr(sys.implementation, '_build', None), 'mpy': getattr(sys.implementation, '_mpy', None),
    'slot': slot, 'version': ver or ('dev' if not slot else None), 'supports_setup': sup,
    'name': d.get('name'), 'profile': d.get('profile'), 'wifi_ssid': ssid if isinstance(ssid, str) else '',
    'wifi_in_device_json': bool(w), 'wifi_networks': nets, 'wifi_connected': wc, 'wifi_ip': wip,
    'legacy_secrets': ls is not None,
    'token_set': bool(d.get('control_token') or getattr(ls, 'CONTROL_TOKEN', '')),
    'tz': d.get('tz'), 'channel': d.get('channel'), 'auto_update': d.get('auto_update'),
    'reset_cause': rc, 'uptime_ms': up, 'power': pw, 'sense': sense,
    'free': s[0] * s[3]}))
"""

SCAN_CODE = r"""
import network, json, time
w = network.WLAN(network.STA_IF)
w.active(True)
try:
    w.disconnect()   # scanning while the app's connection is up / mid-connect can fail
except Exception:
    pass
time.sleep_ms(200)
out = []
for r in w.scan():
    try:
        name = r[0].decode()
    except Exception:
        continue
    if name:
        out.append([name, r[3], r[4], r[2]])
print(json.dumps(out))
"""

WIFI_TEST_CODE = r"""
import network, time, json, binascii
ssid = binascii.a2b_base64('%s').decode()
pw = binascii.a2b_base64('%s').decode()
w = network.WLAN(network.STA_IF)
w.active(True)
try:
    w.disconnect()
except Exception:
    pass
time.sleep_ms(300)
try:
    w.config(reconnects=1)   # no endless auto-retry on a wrong password
except Exception:
    pass
w.connect(ssid, pw)
names = {}
for n in dir(network):
    if n.startswith('STAT_'):
        names[getattr(network, n)] = n[5:].lower()
fail = [getattr(network, n) for n in ('STAT_WRONG_PASSWORD', 'STAT_NO_AP_FOUND', 'STAT_CONNECT_FAIL',
        'STAT_HANDSHAKE_TIMEOUT', 'STAT_ASSOC_FAIL', 'STAT_AUTH_FAIL') if hasattr(network, n)]
t = time.ticks_ms()
st = None
while time.ticks_diff(time.ticks_ms(), t) < %d:
    st = w.status()
    if w.isconnected() or st in fail:
        break
    time.sleep_ms(250)
ok = w.isconnected()
ip = w.ifconfig()[0] if ok else ''
try:
    w.disconnect()
    w.config(reconnects=-1)
except Exception:
    pass
print(json.dumps({'ok': ok, 'ip': ip, 'status': names.get(st, str(st))}))
"""

READ_CODE = r"""
import binascii
try:
    with open('%s', 'rb') as f:
        print(binascii.b2a_base64(f.read()).decode().strip())
except OSError:
    print('-')
"""

HASH_CODE = r"""
import hashlib, binascii
h = hashlib.sha256()
with open('%s', 'rb') as f:
    while True:
        b = f.read(512)
        if not b:
            break
        h.update(b)
print(binascii.hexlify(h.digest()).decode())
"""


class Panel:
    """High-level panel operations over a RawRepl."""

    def __init__(self, repl: RawRepl):
        self.repl = repl

    @classmethod
    def open(cls, port: str, transport: Any = None) -> Panel:
        repl = RawRepl(port, transport)
        try:
            repl.enter()
        except BaseException:
            repl.close()
            raise
        return cls(repl)

    def info(self) -> dict[str, Any]:
        return self.repl.exec_json(INFO_CODE, "board info")

    def rollback(self) -> dict[str, Any]:
        """Previous slot + hold automatic updates (the BOOT-button recovery). Takes effect at the next reset."""
        return self.repl.exec_json(ROLLBACK_CODE, "roll back")

    def scan_wifi(self) -> list[dict[str, Any]]:
        """Networks the panel itself sees (2.4 GHz), one per SSID (strongest), strongest first."""
        rows = self.repl.exec_json(SCAN_CODE, "wifi scan", timeout=20)
        best: dict[str, dict[str, Any]] = {}
        for row in rows if isinstance(rows, list) else []:
            try:
                ssid, rssi, auth, ch = str(row[0]), int(row[1]), int(row[2]), int(row[3])
            except (TypeError, ValueError, IndexError):
                continue
            if ssid not in best or rssi > best[ssid]["rssi"]:
                best[ssid] = {"ssid": ssid, "rssi": rssi, "secure": auth != 0, "channel": ch}
        return sorted(best.values(), key=lambda n: -n["rssi"])

    def test_wifi(self, ssid: str, password: str, timeout_s: float = 20.0) -> dict[str, Any]:
        """Try the credentials on the panel: {"ok", "ip", "status", "problem"}; problem is None on success, else
        "wrong password", "network not found" or "could not connect" (status: the raw STAT_ name)."""
        code = WIFI_TEST_CODE % (b64(ssid.encode()), b64(password.encode()), int(timeout_s * 1000))
        r = self.repl.exec_json(code, "wifi test", timeout=timeout_s + 10)
        if not isinstance(r, dict):
            raise PanelUsbError("wifi test: unexpected reply from the panel")
        st = str(r.get("status") or "")
        r["problem"] = None if r.get("ok") else (
            "wrong password" if st in ("wrong_password", "handshake_timeout", "auth_fail", "202", "204")
            else "network not found" if st in ("no_ap_found", "201") else "could not connect")
        return r

    def read_file(self, path: str) -> bytes | None:
        line = _last_line(self.repl.exec(READ_CODE % path, f"read {path}"))
        if line == "-":
            return None
        try:
            return binascii.a2b_base64(line)
        except (binascii.Error, ValueError) as e:
            raise PanelUsbError(f"read {path}: garbled reply") from e

    def file_sha256(self, path: str) -> str:
        return _last_line(self.repl.exec(HASH_CODE % path, f"hash {path}"))

    def write_file_atomic(self, path: str, data: bytes) -> None:
        """<path>.tmp in chunks, check its sha256 on the board, os.rename over path, check again.
        Large files go in several snippets of WRITE_PIECE bytes (the first creates the file, the rest append)."""
        tmp = path + ".tmp"
        want = hashlib.sha256(data).hexdigest()

        def snippet(piece: bytes, mode: str) -> str:
            lines = ["import binascii", f"f = open({tmp!r}, {mode!r})", "try:"]
            lines += [f"    f.write(binascii.a2b_base64({b64(piece[i:i + B64_LINE])!r}))"
                      for i in range(0, len(piece), B64_LINE)] or ["    pass"]
            lines += ["finally:", "    f.close()"]
            return "\n".join(lines) + "\n"

        def _remove_tmp() -> None:
            try:
                self.repl.exec(f"import os\ntry:\n    os.remove({tmp!r})\nexcept OSError:\n    pass\n", f"cleanup {tmp}")
            except PanelUsbError:
                pass

        try:
            pieces = [data[i:i + WRITE_PIECE] for i in range(0, len(data), WRITE_PIECE)] or [b""]
            for n, piece in enumerate(pieces):
                self.repl.exec(snippet(piece, "wb" if n == 0 else "ab"), f"write {tmp}")
            if self.file_sha256(tmp) != want:
                raise PanelUsbError(f"{tmp} did not verify on the panel (nothing replaced)")
            self.repl.exec(f"import os\nos.rename({tmp!r}, {path!r})\n", f"rename {path}")
        except BaseException:
            _remove_tmp()
            raise
        if self.file_sha256(path) != want:
            _remove_tmp()
            raise PanelUsbError(f"{path} did not verify after the rename")

    def read_device_json(self) -> dict[str, Any] | None:
        """The board's device.json (None if absent). Raises on a file that exists but doesn't parse."""
        raw = self.read_file(DEVICE_JSON)
        if raw is None:
            return None
        try:
            obj = json.loads(raw)
        except ValueError as e:
            raise PanelUsbError("the panel's device.json is not valid JSON") from e
        if not isinstance(obj, dict):
            raise PanelUsbError("the panel's device.json is not a JSON object")
        return obj

    def write_device_json(self, obj: dict[str, Any]) -> None:
        self.write_file_atomic(DEVICE_JSON, json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    def reset(self) -> None:
        self.repl.reset()

    def enter_bootloader(self) -> None:
        """Schedule machine.bootloader() so the chip re-enumerates in ROM download mode, then close the port."""
        try:
            self.repl.exec(BOOTLOADER_CODE, "bootloader", timeout=3)
        finally:
            self.repl.in_raw = False
            self.repl.close()

    def close(self) -> None:
        self.repl.close()
