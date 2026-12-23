"""A fake MicroPython board on a fake serial port, for panel_usb / panel_setup tests.

Speaks the raw REPL byte protocol the way MicroPython v1.29 (and mpremote's pyboard.py) do:
friendly REPL + Ctrl-C, Ctrl-A -> banner, raw-paste (``\\x05A\\x01`` -> ``R\\x01`` + LE window, ``\\x01``
refills, ``\\x04`` end -> ``\\x04`` ack) or plain raw (``\\x04`` -> ``OK``), then ``out\\x04err\\x04>``.
Snippets run in CPython against an in-memory flash with fake os/sys/time/machine/network modules.
"""

from __future__ import annotations

import builtins
import contextlib
import hashlib
import io
import json
import traceback
import types

BANNER = b"raw REPL; CTRL-B to exit\r\n>"


class FakeNetwork:
    STAT_IDLE, STAT_CONNECTING, STAT_GOT_IP = 1000, 1001, 1010
    STAT_NO_AP_FOUND, STAT_WRONG_PASSWORD, STAT_HANDSHAKE_TIMEOUT = 201, 202, 204
    STA_IF = 0

    def __init__(self, networks: dict[str, str], visible: list[tuple[str, int, int]] | None = None):
        self.networks = networks            # ssid -> password the "AP" accepts
        self.visible = visible or [(s, -50, 3) for s in networks]
        self.connected = False
        self.status_code = self.STAT_IDLE
        self.attempts: list[tuple[str, str]] = []
        self.reconnects = None
        net = self

        class WLAN:
            def __init__(self, _iface):
                pass

            def active(self, *a):
                return True

            def disconnect(self):
                net.connected = False

            def scan(self):
                return [(s.encode(), b"\x00" * 6, 6, rssi, auth, False) for s, rssi, auth in net.visible] + \
                       [(b"", b"\x00" * 6, 1, -40, 3, True)]

            def connect(self, ssid, pw):
                net.attempts.append((ssid, pw))
                if ssid not in net.networks:
                    net.status_code = net.STAT_NO_AP_FOUND
                elif net.networks[ssid] != pw:
                    net.status_code = net.STAT_WRONG_PASSWORD
                else:
                    net.connected, net.status_code = True, net.STAT_GOT_IP

            def status(self):
                return net.status_code

            def isconnected(self):
                return net.connected

            def ifconfig(self):
                return ("192.168.1.77", "255.255.255.0", "192.168.1.1", "192.168.1.1")

            def config(self, **kw):
                net.reconnects = kw.get("reconnects", net.reconnects)

        self.module = types.ModuleType("network")
        self.module.WLAN = WLAN
        for k in dir(self):
            if k.startswith("STAT_") or k == "STA_IF":
                setattr(self.module, k, getattr(self, k))


class FakeBoard:
    """Fake serial transport (write/read/in_waiting/close) + the board behind it."""

    def __init__(self, files: dict[str, bytes] | None = None, supports_setup: bool = True, raw_paste: bool = True,
                 window: int = 32, networks: dict[str, str] | None = None, device_id: bytes = b"\xa1\xb2\xc3\xd4\xe5\xf6",
                 legacy_secrets: dict[str, object] | None = None, corrupt_writes: bool = False,
                 fail_writes: bool = False, mpy: int = 11014, mp_version: tuple = (1, 29, 0, ""),
                 has_bootloader: bool = True):
        self.fs: dict[str, bytes] = dict(files or {})
        self.dirs = {"/", "/slot_a", "/slot_b"}
        self.supports_setup = supports_setup
        self.raw_paste = raw_paste
        self.window = window
        self.net = FakeNetwork(networks or {"Home": "correct horse"})
        self.device_id = device_id
        self.legacy_secrets = legacy_secrets
        self.corrupt_writes = corrupt_writes
        self.fail_writes = fail_writes
        self.mpy = mpy
        self.mp_version = mp_version
        self.has_bootloader = has_bootloader
        self.open_files = 0
        self.sys_path = ["", ".frozen", "/lib"]
        self.mode = "app"          # app -> friendly -> raw
        self.out = bytearray()
        self.buf = bytearray()
        self.paste = False
        self.paste_count = 0
        self.esc = bytearray()
        self.execs: list[str] = []
        self.reset_scheduled = False
        self.bootloader_scheduled = False
        self.closed = False
        self.written = bytearray()  # everything the host sent (tests grep it for secrets)

    # --- serial API ---------------------------------------------------------------------------------
    @property
    def in_waiting(self) -> int:
        return len(self.out)

    def read(self, n: int = 1) -> bytes:
        b = bytes(self.out[:n])
        del self.out[:n]
        return b

    def write(self, data: bytes) -> int:
        if self.closed:
            raise OSError("port closed")
        self.written += data
        for c in data:
            self._byte(bytes([c]))
        return len(data)

    def close(self) -> None:
        self.closed = True

    # --- protocol ------------------------------------------------------------------------------------
    def _byte(self, c: bytes) -> None:
        if self.mode == "app":
            if c == b"\x03":
                self.out += b"Traceback...\r\nKeyboardInterrupt: \r\nMicroPython v1.29.0\r\n>>> "
                self.mode = "friendly"
            return
        if self.mode == "friendly":
            if c == b"\x01":
                self.mode = "raw"
                self.out += b"\r\n" + BANNER
            elif c == b"\x03":
                self.out += b"\r\n>>> "
            return
        # raw mode
        if self.paste:
            if c == b"\x04":
                self.paste = False
                self.out += b"\x04"
                self._run(bytes(self.buf))
                self.buf.clear()
                return
            self.buf += c
            self.paste_count += 1
            if self.paste_count >= self.window:
                self.paste_count = 0
                self.out += b"\x01"
            return
        if self.esc or c == b"\x05":
            self.esc += c
            if len(self.esc) == 3:
                if bytes(self.esc) == b"\x05A\x01":
                    if self.raw_paste:
                        self.out += b"R\x01" + self.window.to_bytes(2, "little")
                        self.paste, self.paste_count = True, 0
                    else:
                        self.out += b"R\x00"
                self.esc.clear()
            return
        if c == b"\x04":
            self.out += b"OK"
            self._run(bytes(self.buf))
            self.buf.clear()
        elif c == b"\x02":
            self.mode = "friendly"
            self.out += b"\r\n>>> "
        elif c == b"\x01":
            self.buf.clear()
            self.out += b"\r\n" + BANNER
        elif c == b"\x03":
            self.buf.clear()
        else:
            self.buf += c

    def _run(self, code: bytes) -> None:
        src = code.decode()
        self.execs.append(src)
        out, err = io.StringIO(), ""
        try:
            with contextlib.redirect_stdout(out):
                exec(compile(src, "<stdin>", "exec"), self._globals())
        except Exception as e:  # noqa: BLE001
            err = "Traceback (most recent call last):\r\n  File \"<stdin>\", line 1\r\n%s: %s\r\n" % (
                type(e).__name__, e)
        self.out += out.getvalue().replace("\n", "\r\n").encode() + b"\x04" + err.encode() + b"\x04>"

    # --- the board's modules ------------------------------------------------------------------------------
    def _globals(self) -> dict:
        board = self

        class FFile:
            def __init__(self, path, mode):
                self.path, self.mode, self.closed = path, mode, False
                if "w" in mode:
                    self.buf = io.BytesIO()
                elif "a" in mode:
                    self.buf = io.BytesIO(board.fs.get(path, b""))
                    self.buf.seek(0, io.SEEK_END)
                else:
                    if path not in board.fs:
                        raise OSError(2, "ENOENT")
                    self.buf = io.BytesIO(board.fs[path])
                board.open_files += 1

            def read(self, n=-1):
                b = self.buf.read(n)
                return b if "b" in self.mode else b.decode()

            def write(self, data):
                data = data.encode() if isinstance(data, str) else bytes(data)
                if board.fail_writes:
                    self.buf.write(data[:4])
                    raise OSError(28, "ENOSPC")
                if board.corrupt_writes:
                    data = data[:-1] + b"#"
                return self.buf.write(data)

            def close(self):
                if not self.closed:
                    self.closed = True
                    board.open_files -= 1
                    if "w" in self.mode or "a" in self.mode:
                        board.fs[self.path] = self.buf.getvalue()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

        def fopen(path, mode="r"):
            return FFile(path, mode)

        os_mod = types.ModuleType("os")

        def rename(a, b):
            if a not in board.fs:
                raise OSError(2, "ENOENT")
            board.fs[b] = board.fs.pop(a)

        def remove(p):
            if p not in board.fs:
                raise OSError(2, "ENOENT")
            del board.fs[p]

        def mkdir(d):
            if d in board.dirs:
                raise OSError(17, "EEXIST")
            board.dirs.add(d)

        def rmdir(d):
            d = d.rstrip("/") or "/"
            if d not in board.dirs:
                raise OSError(2, "ENOENT")
            pre = d.rstrip("/") + "/"
            if any(p.startswith(pre) for p in board.fs):
                raise OSError(39, "ENOTEMPTY")
            board.dirs.discard(d)

        def listdir(d):
            d = d.rstrip("/") or "/"
            if d not in board.dirs:
                raise OSError(2, "ENOENT")
            pre = d.rstrip("/") + "/"
            entries = {p[len(pre):].split("/")[0] for p in board.fs if p.startswith(pre)}
            entries |= {sub[len(pre):].split("/")[0] for sub in board.dirs if sub != d and sub.startswith(pre)}
            return sorted(entries)

        os_mod.rename, os_mod.remove, os_mod.mkdir, os_mod.rmdir = rename, remove, mkdir, rmdir
        os_mod.statvfs = lambda p: (4096, 4096, 512, 380, 380, 0, 0, 0, 0, 255)
        os_mod.listdir = listdir

        sys_mod = types.ModuleType("sys")
        sys_mod.path = board.sys_path
        sys_mod.implementation = types.SimpleNamespace(version=board.mp_version, _build="ESP32_GENERIC_S3",
                                                       _mpy=board.mpy)
        time_mod = types.ModuleType("time")
        clock = [0]

        def sleep_ms(ms):
            clock[0] += ms

        def ticks_ms():
            clock[0] += 1
            return clock[0]

        time_mod.sleep_ms, time_mod.ticks_ms = sleep_ms, ticks_ms
        time_mod.ticks_diff = lambda a, b: a - b

        machine = types.ModuleType("machine")
        machine.unique_id = lambda: board.device_id

        class Timer:
            ONE_SHOT = 0

            def __init__(self, n):
                pass

            def init(self, mode=0, period=0, callback=None):
                board.reset_scheduled = True
                if callback is not None:
                    callback(self)

        def reset():
            board.reset_scheduled = True

        def bootloader():
            board.bootloader_scheduled = True

        machine.Timer, machine.reset = Timer, reset
        if board.has_bootloader:
            machine.bootloader = bootloader

        devices = types.ModuleType("devices")
        devices.DEVICE_KEYS = ("name", "profile") + (("wifi", "tz", "control_token") if board.supports_setup else ())
        mods = {"os": os_mod, "sys": sys_mod, "time": time_mod, "machine": machine, "network": board.net.module,
                "devices": devices}
        if board.legacy_secrets is not None:
            ls = types.ModuleType("local_secrets")
            for k, v in board.legacy_secrets.items():
                setattr(ls, k, v)
            mods["local_secrets"] = ls
        real_import = builtins.__import__

        def imp(name, globals=None, locals=None, fromlist=(), level=0):
            if name in mods:
                return mods[name]
            if name == "local_secrets":
                raise ImportError("no module named 'local_secrets'")
            if name in ("json", "binascii", "hashlib"):
                return real_import(name, globals, locals, fromlist, level)
            raise ImportError(f"no module named {name!r}")

        b = dict(vars(builtins))
        b["__import__"], b["open"] = imp, fopen
        return {"__builtins__": b, "__name__": "__main__"}


def slot_files(version: str = "0.6.0", device: dict | None = None) -> dict[str, bytes]:
    m = {"version": version, "entry": "lumitron_coord"}
    feed = b'{"manifest":' + json.dumps(m).encode() + b',"sig":"' + b"0" * 128 + b'"}'
    out = {"/slot.json": json.dumps({"active": "a", "prev": None, "trials_left": None}).encode(),
           "/slot_a/manifest.json": feed}
    if device is not None:
        out["/device.json"] = json.dumps(device).encode()
    return out


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


__all__ = ["FakeBoard", "slot_files", "sha", "traceback"]
