"""
lumitron_net.py -- Async WiFi + NTP for the coordinator and scenes (never blocks a frame).

  net = lumitron_net.Net()
  await net.connect(ctx)        # once at boot; cyan scan beam on the top row while waiting
  await net.sync_time()         # async SNTP (no blocking ntptime.settime())
  asyncio.create_task(net.maintain())   # reconnect with backoff, NTP resync every 6 h

Credentials from device.json "wifi" plus "networks" (devices.local_settings; legacy fallback: local_secrets.py).
With more than one known network, each connect scans and joins the strongest one in range. On desktop Python every
call succeeds immediately (the OS already has the network and the clock).

Only DNS (socket.getaddrinfo) can block briefly; it runs at boot and on resync.
"""

import time

try:
    import network
    import machine
    import socket
    import struct
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False

from lumitron_run import sleep_ms, ticks_add, ticks_diff, ticks_ms

import devices

_S = devices.local_settings()
WIFI_SSID = _S["wifi_ssid"]
WIFI_PASS = _S["wifi_pass"]
NETWORKS = _S["networks"]   # [(ssid, password)], the first is WIFI_SSID
NTP_HOST = _S["ntp_host"]
del _S

CONNECT_TIMEOUT_MS = 12000
NTP_TIMEOUT_MS = 2000
NTP_RESYNC_S = 6 * 3600
NTP_RETRY_MIN_S = 60          # after a failed sync: retry in 1 min, doubling ...
NTP_RETRY_MAX_S = 3600        # ... up to 1 h (DNS lookups block, so never hammer them)
EAGAIN = 11
HEALTH_CHECK_MS = 5000
BACKOFF_MAX_MS = 120000


def pick_network(known, seen):
    """The known (ssid, password) with the strongest signal among `seen` [(ssid, rssi)]; the first known one
    when none is in range (it may be hidden, or the scan missed it)."""
    best, best_rssi = None, None
    for ssid, rssi in seen:
        if best_rssi is None or rssi > best_rssi:
            for k in known:
                if k[0] == ssid:
                    best, best_rssi = k, rssi
                    break
    return best or known[0]


def _ntp_delta():
    # Seconds between the NTP epoch (1900) and this port's time epoch (1970 or 2000)
    return 2208988800 if time.gmtime(0)[0] == 1970 else 3155673600


class Net:
    def __init__(self, hostname=None):
        self.wlan = None
        self.hostname = hostname
        self.ip = ""
        self.ssid = WIFI_SSID         # the network last tried / joined
        self.connected = not IS_MICROPYTHON
        self.last_sync_ms = None
        self.synced = not IS_MICROPYTHON
        self.reconnects = 0
        self.ntp_addr = None          # last resolved NTP server (fallback when DNS fails)
        self.next_ntp_ms = None       # earliest time for the next sync attempt
        self.ntp_retry_s = NTP_RETRY_MIN_S
        if IS_MICROPYTHON:
            self.wlan = network.WLAN(network.STA_IF)

    def is_connected(self):
        if not IS_MICROPYTHON:
            return True
        return self.wlan.isconnected()

    def _start_connect(self):
        w = self.wlan
        if self.hostname and hasattr(network, "hostname"):
            try:
                network.hostname(self.hostname)
            except Exception as e:
                print("[net] hostname failed: %s" % e)
        w.active(True)
        if not w.isconnected():
            ssid, pw = NETWORKS[0] if len(NETWORKS) < 2 else pick_network(NETWORKS, self._scan())
            self.ssid = ssid
            w.connect(ssid, pw)

    def _scan(self):
        """[(ssid str, rssi)] in range; [] if the scan fails (blocks ~2 s, only when connecting)."""
        try:
            found = self.wlan.scan()
        except Exception as e:
            print("[net] scan failed: %s" % e)
            return []
        out = []
        for ap in found:
            try:
                out.append((ap[0].decode(), ap[3]))
            except Exception:
                pass
        return out

    def _on_connected(self):
        w = self.wlan
        try:
            w.config(pm=getattr(network.WLAN, "PM_NONE", 0))  # low-latency UDP reception
        except Exception:
            pass
        self.ip = w.ifconfig()[0]
        self.connected = True
        print("[net] WiFi connected: %s" % self.ip)

    async def connect(self, ctx=None, timeout_ms=CONNECT_TIMEOUT_MS):
        """Connect (or confirm an existing connection). With ctx, draws the cyan scan beam
        on the top row while waiting. Returns True when connected."""
        if not IS_MICROPYTHON:
            return True
        if not WIFI_SSID:
            print("[net] no Wi-Fi configured (device.json \"wifi\": run Set up panel)")
            return False
        if self.wlan.isconnected():
            if not self.connected:
                self._on_connected()
            return True
        try:
            self._start_connect()
            print("[net] Connecting to WiFi: %s..." % self.ssid)
        except Exception as e:
            print("[net] connect error: %s" % e)
            return False
        t0 = ticks_ms()
        pos = 0
        step = 1
        while not self.wlan.isconnected() and ticks_diff(ticks_ms(), t0) < timeout_ms:
            if ctx is not None:
                _draw_scan(ctx, pos)
                await ctx.present()
                pos += step
                if pos <= 0 or pos >= ctx.cols - 1:
                    step = -step
            else:
                await sleep_ms(100)
        if ctx is not None:
            ctx.out.clear()
        if self.wlan.isconnected():
            self._on_connected()
            return True
        self.connected = False
        print("[net] WiFi connection timed out")
        return False

    async def sync_time(self, host=NTP_HOST, timeout_ms=NTP_TIMEOUT_MS):
        """Async SNTP: set the RTC to UTC. Returns True on success."""
        if not IS_MICROPYTHON:
            return True
        if not self.is_connected():
            return False
        s = None
        ok = False
        try:
            try:
                addr = socket.getaddrinfo(host, 123)[0][-1]  # blocking DNS (bounded by backoff)
                self.ntp_addr = addr
            except OSError:
                addr = self.ntp_addr
                if addr is None:
                    raise
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(addr)  # only accept replies from that server
            s.setblocking(False)
            pkt = bytearray(48)
            pkt[0] = 0x1B  # LI = 0, VN = 3, Mode = 3 (client)
            s.send(pkt)
            t0 = ticks_ms()
            data = None
            while ticks_diff(ticks_ms(), t0) < timeout_ms:
                try:
                    data = s.recv(48)
                    break
                except OSError as e:
                    if e.args and e.args[0] != EAGAIN:
                        raise
                    await sleep_ms(20)
            delta = _ntp_delta()
            raw = struct.unpack("!I", data[40:44])[0] if data and len(data) >= 48 else 0
            if (not data or len(data) < 48 or (data[0] & 7) != 4   # not a server reply
                    or (data[0] >> 6) == 3                           # server unsynchronized
                    or data[1] == 0 or data[1] > 15                  # kiss-o'-death / bad stratum
                    or raw <= delta):
                print("[net] NTP: no valid reply from %s" % host)
            else:
                tm = time.gmtime(raw - delta)
                if tm[0] < 2024:
                    print("[net] NTP: implausible time %d" % tm[0])
                else:
                    machine.RTC().datetime((tm[0], tm[1], tm[2], tm[6] + 1, tm[3], tm[4], tm[5], 0))
                    self.synced = True
                    self.last_sync_ms = ticks_ms()
                    print("[net] NTP time set: %04d-%02d-%02d %02d:%02d:%02d UTC" % tm[:6])
                    ok = True
        except Exception as e:
            print("[net] NTP error: %s" % e)
        finally:
            if s is not None:
                s.close()
        if ok:
            self.ntp_retry_s = NTP_RETRY_MIN_S
            self.next_ntp_ms = ticks_add(ticks_ms(), NTP_RESYNC_S * 1000)
        else:
            self.next_ntp_ms = ticks_add(ticks_ms(), self.ntp_retry_s * 1000)
            self.ntp_retry_s = min(NTP_RETRY_MAX_S, self.ntp_retry_s * 2)
        return ok

    async def maintain(self):
        """Background task: keep WiFi up (backoff, no animation) and resync NTP periodically."""
        if not IS_MICROPYTHON or not WIFI_SSID:
            return
        backoff = 2000
        while True:
            if not self.wlan.isconnected():
                self.connected = False
                self.reconnects += 1
                try:
                    self.wlan.disconnect()
                except Exception:
                    pass
                ok = await self.connect(None, CONNECT_TIMEOUT_MS)
                if ok:
                    backoff = 2000
                    await self.sync_time()
                else:
                    await sleep_ms(backoff)
                    backoff = min(BACKOFF_MAX_MS, backoff * 2)
                    continue
            if self.next_ntp_ms is None or ticks_diff(ticks_ms(), self.next_ntp_ms) >= 0:
                await self.sync_time()  # schedules its own next attempt (resync or backoff)
            await sleep_ms(HEALTH_CHECK_MS)


def _draw_scan(ctx, pos):
    """Cyan scanning beam on the top row (same look as demo_time / lumitron_mouse)."""
    fb = ctx.fb
    cols = ctx.cols
    for i in range(len(fb)):
        fb[i] = 0
    span = 4 if cols >= 20 else 2
    row = (ctx.rows - 1) * cols
    for x in range(cols):
        d = x - pos if x >= pos else pos - x
        if d == 0:
            r, g, b = 80, 240, 255
        elif d <= span:
            f = 1.0 - d / float(span + 1)
            f *= f
            r, g, b = int(20 * f), int(160 * f), int(235 * f)
        else:
            continue
        o = (row + x) * 3
        fb[o] = r
        fb[o + 1] = g
        fb[o + 2] = b
