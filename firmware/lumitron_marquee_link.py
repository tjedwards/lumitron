"""
Lumitron -- Non-Blocking UDP Receiver for the Marquee scene ("marquee stream v1", port 5011)

The PC companion sends the live information (weather, alerts, news) the Marquee scene shows. Best effort, no
token, ASCII, one datagram = a header line plus 0..N item lines, each ending in "\\n", <= 1200 bytes:

    Q 1 <set_id> <part> <parts>\\n
    <kind> <prio> <ttl_s> <text>\\n          (repeated)

  `1` is the stream version: another version ignores the whole datagram; extra header fields are ignored.
  set_id 1..65535 (changes whenever the set's content changes), part 0..parts-1, parts 1..8.
  parts = 0 (with part 0 and no item lines) is a CLEAR: drop all feed items now.
  kind: one lowercase letter (w weather now, f forecast, a alert, n news, i other info, s structured status);
        unknown kinds are ignored. prio 0..9, ttl_s 1..86400, text printable ASCII (0x20..0x7E), at most 160
        bytes (longer is truncated), may carry {icon} tokens. Malformed item lines are skipped.
  `s` is not text: space separated key=value (icon=<token> temp=<int> unit=F|C hi=<int> lo=<int>).

The receiver assembles the parts of one set_id; a datagram with another set_id starts a new pending set, and when
all parts of the pending set are in, it replaces the feed items (at most 32). Items expire `ttl_s` after the last
complete set that contained them. `BPING\\n` is answered with `BPONG Q 1\\n`. poll() drains a bounded number of
datagrams; a failed bind (port busy) leaves the receiver inert, so the scene simply runs standalone.
"""

import socket

try:
    import time
except ImportError:  # pragma: no cover
    time = None

DEFAULT_UDP_PORT = 5011
STREAM_VERSION = b"1"
MAX_PACKET = 1400
MAX_DRAIN = 8
MAX_ITEMS = 32
MAX_TEXT = 160
MAX_PARTS = 8
KINDS = "wfanis"


def _ticks_ms():
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.time() * 1000)


def _tdiff(a, b):
    """a - b for tick values (wraps at 2**30 like MicroPython's ticks_ms)."""
    d = (a - b) & 0x3FFFFFFF
    return d - 0x40000000 if d >= 0x20000000 else d


def _item(line):
    """One item line -> (kind, prio, ttl_s, text) or None (malformed / unknown kind)."""
    try:
        if line.endswith(b"\r"):
            line = line[:-1]
        f = line.split(b" ", 3)
        if len(f) != 4 or len(f[0]) != 1 or len(f[1]) != 1:
            return None
        kind = chr(f[0][0])
        if kind not in KINDS:
            return None
        if not 48 <= f[1][0] <= 57:
            return None
        prio = f[1][0] - 48
        ttl = int(f[2])
        if not 1 <= ttl <= 86400:
            return None
        text = f[3][:MAX_TEXT]
        if not text:
            return None
        for c in text:
            if c < 32 or c > 126:
                return None
        return (kind, prio, ttl, text.decode())
    except Exception:
        return None


def parse(data):
    """Parse one datagram -> ("clear",) | ("set", set_id, part, parts, [(kind, prio, ttl_s, text), ...]) | None."""
    try:
        if not data or data[0] != 81:  # ord('Q')
            return None
        lines = data.split(b"\n")
        head = lines[0].split()
        if len(head) < 5 or head[0] != b"Q" or head[1] != STREAM_VERSION:
            return None
        sid = int(head[2])
        part = int(head[3])
        parts = int(head[4])
    except Exception:
        return None
    body = [ln for ln in lines[1:] if ln.strip()]
    if parts == 0:
        if part == 0 and not body and 0 <= sid <= 65535:
            return ("clear",)
        return None
    if not (1 <= sid <= 65535 and 1 <= parts <= MAX_PARTS and 0 <= part < parts):
        return None
    items = []
    for ln in body:
        it = _item(ln)
        if it is not None:
            items.append(it)
            if len(items) >= MAX_ITEMS:
                break
    return ("set", sid, part, parts, items)


def parse_status(text):
    """The `s` item's key=value text -> dict of str (bad fields skipped)."""
    out = {}
    for tok in text.split():
        k, eq, v = tok.partition("=")
        if eq and k:
            out[k] = v
    return out


class MarqueeReceiver:
    """Non-blocking UDP marquee-stream listener (port 5011)."""

    def __init__(self, port=DEFAULT_UDP_PORT):
        self.port = int(port)
        self.sock = None
        self.packets_received = 0
        self.version = 0          # bumps whenever the feed content changes (set replaced / cleared / expired)
        self.set_id = 0
        self.feed = []            # [kind, prio, text, expiry_ms]
        self.last_ms = None
        self._pend_id = 0
        self._pend_total = 0
        self._pend = {}
        self._open()

    def _open(self):
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            except Exception:
                pass
            sock.bind(("0.0.0.0", self.port))
            sock.setblocking(False)
            self.sock = sock
            print("[lumitron_marquee_link] Listening for marquee-stream UDP on port %d" % self.port)
        except Exception as e:
            print("[lumitron_marquee_link] bind %d failed (%s): running standalone" % (self.port, e))
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            self.sock = None

    # --- assembly (also used directly by the tests) -----------------------------------------
    def apply(self, msg, now_ms):
        """Feed one parse() result in. Returns True when the feed content changed."""
        if msg is None:
            return False
        if msg[0] == "clear":
            self._pend_id = 0
            self._pend = {}
            had = bool(self.feed)
            self.feed = []
            self.set_id = 0
            if had:
                self.version += 1
            return had
        _, sid, part, parts, items = msg
        if sid != self._pend_id or parts != self._pend_total:
            self._pend_id = sid
            self._pend_total = parts
            self._pend = {}
        self._pend[part] = items
        if len(self._pend) < parts:
            return False
        flat = []
        for p in range(parts):
            flat.extend(self._pend.get(p, ()))
        flat = flat[:MAX_ITEMS]
        self._pend = {}
        self._pend_id = 0
        self._pend_total = 0
        old = [(f[0], f[1], f[2]) for f in self.feed]
        new = [(k, p, t) for (k, p, _, t) in flat]
        self.feed = [[k, p, t, now_ms + ttl * 1000] for (k, p, ttl, t) in flat]
        self.set_id = sid
        if old != new:
            self.version += 1
            return True
        return False

    def expire(self, now_ms):
        keep = [f for f in self.feed if _tdiff(f[3], now_ms) > 0]
        if len(keep) != len(self.feed):
            self.feed = keep
            self.version += 1
            return True
        return False

    def poll(self, now_ms=None):
        """Drain the socket (bounded), assemble sets, expire old items. True when the feed content changed."""
        if now_ms is None:
            now_ms = _ticks_ms()
        changed = False
        sock = self.sock
        if sock is not None:
            for _ in range(MAX_DRAIN):
                try:
                    data, addr = sock.recvfrom(MAX_PACKET)
                except OSError:
                    break
                if not data:
                    continue
                if data[0] == 66 and data.startswith(b"BPING"):  # ord('B')
                    try:
                        sock.sendto(b"BPONG Q 1\n", addr)
                    except OSError:
                        pass
                    continue
                msg = parse(data)
                if msg is not None:
                    self.packets_received += 1
                    self.last_ms = now_ms
                    if self.apply(msg, now_ms):
                        changed = True
        if self.feed and self.expire(now_ms):
            changed = True
        return changed

    def items(self, now_ms=None):
        """Unexpired feed items as [(kind, prio, text)], highest priority first (stable)."""
        if now_ms is None:
            now_ms = _ticks_ms()
        out = [(f[0], f[1], f[2]) for f in self.feed if _tdiff(f[3], now_ms) > 0]
        out.sort(key=lambda t: -t[1])
        return out

    def is_live(self, now_ms=None):
        if self.last_ms is None:
            return False
        if now_ms is None:
            now_ms = _ticks_ms()
        return _tdiff(now_ms, self.last_ms) < 60000

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
