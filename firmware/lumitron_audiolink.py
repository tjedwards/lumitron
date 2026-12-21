"""
Lumitron -- Non-Blocking UDP Audio Receiver (loudness / onsets / 8 bands)

The PC companion streams a coarse spectrum of whatever it is playing at ~30 Hz while an audio-driven
scene (demo_aurora) is playing. Best effort, no token; raw audio never leaves the PC. ASCII,
newline-terminated, <= 64 bytes:

    A 1 <level> <flux> <b0> <b1> <b2> <b3> <b4> <b5> <b6> <b7>\\n

  level  0..255  overall loudness after the host's slow AGC (0 = silence)
  flux   0..255  onset / beat strength (positive spectral flux, AGC'd; a drum hit gives a short spike)
  b0..b7 0..255  8 log-spaced bands, ~60-120, 120-250, 250-500, 500-1k, 1k-2k, 2k-3k, 3k-4.5k, 4.5k-7 kHz
                 (b0 = bass), each with its own slow AGC

The `1` is the stream version: packets with another version are ignored, as are packets with fewer than
12 fields or a non-integer field; out-of-range values are clamped; extra trailing fields are ignored
(forward compatible). `BPING\\n` is answered with `BPONG A 1\\n` (host discovery). While the PC has been
silent for 2 s it only sends 2 Hz keepalives with all values 0.

poll() drains up to 16 queued datagrams: the newest level / bands win, but the MAX flux of the drained
packets is kept, so 30 Hz onsets are not lost at a 30 FPS frame rate. The PC counts as gone after
LIVE_TIMEOUT_MS without a packet. A failed bind (port busy) leaves the receiver inert: poll() returns
None and is_live() False, so the scene simply runs standalone.
"""

import socket

try:
    import time
except ImportError:  # pragma: no cover
    time = None

DEFAULT_UDP_PORT = 5010
LIVE_TIMEOUT_MS = 3000
STREAM_VERSION = b"1"
MAX_PACKET = 64
MAX_DRAIN = 16


def parse(data):
    """Parse one datagram -> (level, flux, (b0..b7)) as ints 0..255, or None."""
    try:
        if not data or data[0] != 65:  # ord('A')
            return None
        parts = data.split()
        if len(parts) < 12 or parts[0] != b"A" or parts[1] != STREAM_VERSION:
            return None
        vals = []
        for i in range(2, 12):
            v = int(parts[i])
            vals.append(0 if v < 0 else (255 if v > 255 else v))
    except Exception:
        return None
    return (vals[0], vals[1], tuple(vals[2:10]))


def _ticks_ms():
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.time() * 1000)


class AudioReceiver:
    """Non-blocking UDP audio-stream listener (port 5010)."""

    def __init__(self, port=DEFAULT_UDP_PORT):
        self.port = int(port)
        self.sock = None
        self.packets_received = 0
        self.sample = None       # latest (level, flux, bands)
        self.last_ms = None      # now_ms at the last packet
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
            print("[lumitron_audiolink] Listening for audio-stream UDP on port %d" % self.port)
        except Exception as e:
            print("[lumitron_audiolink] bind %d failed (%s): running standalone" % (self.port, e))
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            self.sock = None

    def poll(self, now_ms=None):
        """Drain the socket. Returns (level, max_flux, bands) of this call's newest packet, or None."""
        sock = self.sock
        if sock is None:
            return None
        if now_ms is None:
            now_ms = _ticks_ms()
        newest = None
        flux = 0
        for _ in range(MAX_DRAIN):  # bounded: a flood cannot stall a frame
            try:
                data, addr = sock.recvfrom(MAX_PACKET)
            except OSError:
                break
            if not data:
                continue
            if data[0] == 66 and data.startswith(b"BPING"):  # ord('B')
                try:
                    sock.sendto(b"BPONG A 1\n", addr)
                except OSError:
                    pass
                continue
            s = parse(data)
            if s is not None:
                newest = s
                if s[1] > flux:
                    flux = s[1]
        if newest is None:
            return None
        newest = (newest[0], flux, newest[2])
        self.sample = newest
        self.last_ms = now_ms
        self.packets_received += 1
        return newest

    def is_live(self, now_ms=None):
        """True while a packet arrived within LIVE_TIMEOUT_MS."""
        if self.last_ms is None:
            return False
        if now_ms is None:
            now_ms = _ticks_ms()
        d = (now_ms - self.last_ms) & 0x3FFFFFFF
        return d < LIVE_TIMEOUT_MS

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
