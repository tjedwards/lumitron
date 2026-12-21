"""
Lumitron -- Non-Blocking UDP Telemetry Receiver (PC load / temperature / network)

The PC companion streams a coarse system sample at 2 Hz while a telemetry-driven scene
(demo_lava) is playing. Best effort, no token. ASCII, newline-terminated, <= 64 bytes:

    T 1 <cpu_x10> <temp_c_x10> <rx_kbs> <tx_kbs> <mem_x10>\\n

  cpu_x10     0..1000   CPU load in % x 10
  temp_c_x10  -1 | 0..1500   CPU temperature in C x 10 (-1 = unavailable)
  rx_kbs      unsigned  network receive rate, KB/s
  tx_kbs      unsigned  network send rate, KB/s
  mem_x10     -1 | 0..1000   memory use in % x 10 (-1 = unavailable)

The `1` is the stream version: packets with another version are ignored, as are extra trailing
fields and malformed packets. `BPING\\n` is answered with `BPONG T 1\\n` (host discovery).

The PC counts as gone after LIVE_TIMEOUT_MS without a packet. A failed bind (port busy) leaves the
receiver inert: poll() returns None and is_live() False, so the scene simply runs standalone.
"""

import socket

try:
    import time
except ImportError:  # pragma: no cover
    time = None

DEFAULT_UDP_PORT = 5009
LIVE_TIMEOUT_MS = 6000
STREAM_VERSION = b"1"
MAX_PACKET = 64


def parse(data):
    """Parse one datagram -> (cpu 0..1, temp_c or None, rx_kbs, tx_kbs, mem 0..1 or None), or None."""
    try:
        if not data or data[0] != 84:  # ord('T')
            return None
        parts = data.split()
        if len(parts) < 7 or parts[0] != b"T" or parts[1] != STREAM_VERSION:
            return None
        cpu = int(parts[2])
        temp = int(parts[3])
        rx = int(parts[4])
        tx = int(parts[5])
        mem = int(parts[6])
    except Exception:
        return None
    if cpu < 0:
        cpu = 0
    elif cpu > 1000:
        cpu = 1000
    if rx < 0 or tx < 0:
        return None
    return (
        cpu / 1000.0,
        None if temp < 0 else min(temp, 1500) / 10.0,
        rx,
        tx,
        None if mem < 0 else min(mem, 1000) / 1000.0,
    )


def _ticks_ms():
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.time() * 1000)


class TelemetryReceiver:
    """Non-blocking UDP telemetry listener (port 5009)."""

    def __init__(self, port=DEFAULT_UDP_PORT):
        self.port = int(port)
        self.sock = None
        self.packets_received = 0
        self.sample = None       # latest parsed sample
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
            print("[lumitron_telemetry] Listening for telemetry UDP on port %d" % self.port)
        except Exception as e:
            print("[lumitron_telemetry] bind %d failed (%s): running standalone" % (self.port, e))
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            self.sock = None

    def poll(self, now_ms=None):
        """Drain the socket. Returns the newest sample received by this call, or None."""
        sock = self.sock
        if sock is None:
            return None
        if now_ms is None:
            now_ms = _ticks_ms()
        newest = None
        for _ in range(16):  # bounded: a flood cannot stall a frame
            try:
                data, addr = sock.recvfrom(MAX_PACKET)
            except OSError:
                break
            if not data:
                continue
            if data[0] == 66 and data.startswith(b"BPING"):  # ord('B')
                try:
                    sock.sendto(b"BPONG T 1\n", addr)
                except OSError:
                    pass
                continue
            s = parse(data)
            if s is not None:
                newest = s
        if newest is not None:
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
