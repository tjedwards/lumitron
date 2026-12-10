"""
Lumitron -- Screen Protocol v1 test sender (desktop Python only)

Exercises demo_screenshot.py without the host daemon: discovers the panel via
BPING/BPONG, then streams a synthetic test pattern using the same delta-band
encoding the daemon uses (only changed rows travel; a static image costs zero
packets after one settle refresh).

Usage:
  python3 test_screen_sender.py [host] [pattern] [seconds]
    host     panel IP (default 127.0.0.1 for the desktop preview)
    pattern  bars | sweep | clock | still   (default sweep)
    seconds  run time (default 10)
"""

import math
import socket
import sys
import time

PORT = 5006
MAX_PAYLOAD = 1400
FLAG_END = 1
FLAG_FULL = 2
SETTLE_S = 0.5


def discover(sock, host, timeout=3.0):
    deadline = time.time() + timeout
    sock.settimeout(0.25)
    while time.time() < deadline:
        sock.sendto(b"BPING\n", (host, PORT))
        try:
            data, _ = sock.recvfrom(128)
        except socket.timeout:
            continue
        parts = data.split()
        if len(parts) >= 5 and parts[0] == b"BPONG" and parts[1] == b"S":
            return int(parts[2]), int(parts[3]), int(parts[4])
    raise SystemExit("No demo_screenshot.py panel answered on %s:%d" % (host, PORT))


def encode(prev, cur, cols, rows, seq, force_full=False):
    """Return the list of datagrams that turn prev into cur."""
    row_bytes = cols * 3
    max_rows = max(1, MAX_PAYLOAD // row_bytes)
    if force_full or prev is None:
        runs = [(0, rows)]
        flags = FLAG_FULL
    else:
        changed = [cur[r * row_bytes:(r + 1) * row_bytes] != prev[r * row_bytes:(r + 1) * row_bytes] for r in range(rows)]
        runs = []
        r = 0
        while r < rows:
            if changed[r]:
                s = r
                while r < rows and changed[r]:
                    r += 1
                # merge runs separated by tiny gaps (header + extra packet costs more)
                if runs and s - (runs[-1][0] + runs[-1][1]) <= 2:
                    runs[-1] = (runs[-1][0], r - runs[-1][0])
                else:
                    runs.append((s, r - s))
            else:
                r += 1
        flags = 0
        full_pkts = (rows + max_rows - 1) // max_rows
        delta_pkts = sum((n + max_rows - 1) // max_rows for _, n in runs)
        if delta_pkts >= full_pkts and runs:
            runs = [(0, rows)]
            flags = FLAG_FULL
    pkts = []
    for y0, n in runs:
        y = y0
        while y < y0 + n:
            k = min(max_rows, y0 + n - y)
            pkts.append([y, k])
            y += k
    out = []
    for i, (y, k) in enumerate(pkts):
        f = flags | (FLAG_END if i == len(pkts) - 1 else 0)
        out.append(bytes((70, seq & 255, f, y, k)) + bytes(cur[y * row_bytes:(y + k) * row_bytes]))
    return out


def pattern_frame(name, cols, rows, t):
    fb = bytearray(cols * rows * 3)
    for y in range(rows):
        for x in range(cols):
            o = (y * cols + x) * 3
            if name == "bars":
                band = (x * 8) // cols
                c = ((255, 255, 255), (255, 255, 0), (0, 255, 255), (0, 255, 0),
                     (255, 0, 255), (255, 0, 0), (0, 0, 255), (40, 40, 40))[band]
                v = 255 - (y * 255) // max(1, rows - 1)
                fb[o:o + 3] = bytes(ch * v // 255 for ch in c)
            elif name == "sweep":
                d = abs(y - (math.sin(t * 2.0) * 0.5 + 0.5) * (rows - 1))
                v = max(0, 255 - int(d * 60))
                fb[o:o + 3] = bytes((v * x // max(1, cols - 1), v, 255 - v))
            elif name in ("clock", "still"):
                # mostly static field with a small moving dot (clock) or nothing moving (still)
                fb[o:o + 3] = bytes((20, 30 + (y * 100) // rows, 60))
    if name == "clock":
        sec = int(t) % (cols * 2)
        x = sec % cols
        y = rows // 2 + (sec // cols)
        o = (y * cols + x) * 3
        fb[o:o + 3] = b"\xff\xd0\x40"
    return fb


def main():
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    pattern = sys.argv[2] if len(sys.argv) > 2 else "sweep"
    seconds = float(sys.argv[3]) if len(sys.argv) > 3 else 10.0

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    cols, rows, boot = discover(sock, host)
    print("Panel %s: %dx%d (boot %d) | pattern=%s" % (host, cols, rows, boot, pattern))

    prev = None
    seq = 0
    sent_pkts = 0
    sent_bytes = 0
    last_change = time.time()
    settled = False
    t0 = time.time()
    while time.time() - t0 < seconds:
        t = time.time() - t0
        cur = pattern_frame(pattern, cols, rows, t)
        pkts = []
        if cur != prev:
            pkts = encode(prev, cur, cols, rows, seq)
            last_change = time.time()
            settled = False
        elif not settled and time.time() - last_change >= SETTLE_S:
            pkts = encode(None, cur, cols, rows, seq, force_full=True)
            settled = True
        for p in pkts:
            sock.sendto(p, (host, PORT))
            sent_pkts += 1
            sent_bytes += len(p)
        if pkts:
            seq += 1
        prev = cur
        time.sleep(1 / 30.0)
    el = time.time() - t0
    print("Sent %d frames, %d packets, %d bytes (%.1f KB/s)" % (seq, sent_pkts, sent_bytes, sent_bytes / 1024 / el))


if __name__ == "__main__":
    main()
