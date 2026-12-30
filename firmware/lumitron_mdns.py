"""
lumitron_mdns.py -- Minimal mDNS A-record responder for `<hostname>.local` (UDP 5353).

Hostname is deterministic from device_id (`lumitron-<last4hex>`, or `lumitron-desktop` in
the simulator) so the PC companion and printed QR cards can build `http://<host>.local`
without an extra discovery field. Also sets `network.hostname()` on MicroPython so routers
with local DNS resolve the DHCP hostname too.

Zero dependencies, ~0% idle CPU (polls every 100 ms), fails softly when multicast is
unavailable (e.g. restricted sandbox or port 5353 already owned by the OS).
"""

import socket
import struct

from lumitron_run import IS_MICROPYTHON, asyncio, sleep_ms, wait_readable

MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
TTL_S = 120
POLL_MS = 100


def hostname_for(cfg):
    """Deterministic DNS label for this panel: `lumitron-<last4hex>` (lowercase ASCII)."""
    dev = (cfg or {}).get("device_id")
    if isinstance(dev, str) and len(dev) >= 4:
        tail = "".join(c for c in dev[-4:].lower() if "0" <= c <= "9" or "a" <= c <= "f")
        if tail:
            return "lumitron-" + tail
    return "lumitron-desktop"


def _encode_name(name):
    out = bytearray()
    for part in name.split("."):
        b = part.encode()
        out.append(len(b))
        out.extend(b)
    out.append(0)
    return bytes(out)


def _ip_bytes(ip):
    if not ip:
        return None
    parts = ip.split(".")
    if len(parts) != 4:
        return None
    try:
        vals = [int(p) for p in parts]
    except ValueError:
        return None
    if any(v < 0 or v > 255 for v in vals):
        return None
    return bytes(vals)


def _read_qname(pkt, off):
    """Decode one DNS question name (supports compression pointers). Returns (lowercase name, next_off)."""
    labels = []
    jumped = False
    end_off = off
    seen = 0
    n = len(pkt)
    while off < n and seen < 32:
        seen += 1
        ln = pkt[off]
        if ln == 0:
            if not jumped:
                end_off = off + 1
            break
        if (ln & 0xC0) == 0xC0:
            if off + 1 >= n:
                return "", n
            if not jumped:
                end_off = off + 2
                jumped = True
            off = ((ln & 0x3F) << 8) | pkt[off + 1]
            continue
        off += 1
        if off + ln > n:
            return "", n
        labels.append(pkt[off:off + ln].decode("ascii", "ignore").lower())
        off += ln
    return ".".join(labels), end_off


def match_query(pkt, target_fqdn):
    """Return (True, unicast_requested) if `pkt` is a DNS query for `target_fqdn` A/ANY."""
    if len(pkt) < 12:
        return False, False
    flags = (pkt[2] << 8) | pkt[3]
    if flags & 0x8000:
        return False, False  # response, not query
    qdcount = (pkt[4] << 8) | pkt[5]
    off = 12
    for _ in range(min(qdcount, 8)):
        name, off = _read_qname(pkt, off)
        if off + 4 > len(pkt):
            break
        qtype = (pkt[off] << 8) | pkt[off + 1]
        qclass = (pkt[off + 2] << 8) | pkt[off + 3]
        off += 4
        if name == target_fqdn and qtype in (1, 255) and (qclass & 0x7FFF) in (1, 255):
            return True, bool(qclass & 0x8000)
    return False, False


def build_response(target_fqdn, ip_str, ttl=TTL_S):
    """Build an mDNS A-record response packet for `target_fqdn` -> `ip_str`, or None if invalid IP."""
    ipb = _ip_bytes(ip_str)
    if ipb is None:
        return None
    name = _encode_name(target_fqdn)
    # ID=0, QR=1 AA=1 (0x8400), QD=0, AN=1, NS=0, AR=0
    hdr = struct.pack("!HHHHHH", 0, 0x8400, 0, 1, 0, 0)
    # TYPE=A(1), CLASS=IN|cache-flush(0x8001), TTL, RDLENGTH=4
    rr = name + struct.pack("!HHIH", 1, 0x8001, ttl, 4) + ipb
    return hdr + rr


class MdnsResponder:
    def __init__(self, cfg, net):
        self.hostname = hostname_for(cfg)
        self.fqdn = self.hostname + ".local"
        self.net = net
        self.sock = None
        self._task = None

    async def start(self):
        if IS_MICROPYTHON:
            try:
                import network
                if hasattr(network, "hostname"):
                    network.hostname(self.hostname)
            except Exception as e:
                print("[mdns] network.hostname failed: %s" % e)
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            except Exception:
                pass
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except Exception:
                    pass
            s.bind(("0.0.0.0", MDNS_PORT))
            mreq = _ip_bytes(MDNS_ADDR) + b"\x00\x00\x00\x00"
            opt = getattr(socket, "IP_ADD_MEMBERSHIP", 35 if not IS_MICROPYTHON else 3)
            s.setsockopt(socket.IPPROTO_IP, opt, mreq)
            s.setblocking(False)
            self.sock = s
            self._task = asyncio.create_task(self._loop())
            print("[mdns] responding for %s" % self.fqdn)
        except OSError as e:
            if IS_MICROPYTHON and e.args and e.args[0] in (98, 112):
                print("[mdns] native mDNS active for %s" % self.fqdn)
            else:
                print("[mdns] UDP :%d unavailable (%s); IP access still works" % (MDNS_PORT, e))
        except Exception as e:
            print("[mdns] UDP :%d unavailable (%s); IP access still works" % (MDNS_PORT, e))

    def close(self):
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None

    async def _loop(self):
        while self.sock is not None:
            n = 0
            while n < 4:
                try:
                    data, addr = self.sock.recvfrom(512)
                except OSError:
                    break
                except AttributeError:
                    return
                n += 1
                ok, unicast = match_query(data, self.fqdn)
                if ok:
                    ip = getattr(self.net, "ip", "") or ""
                    pkt = build_response(self.fqdn, ip)
                    if pkt is not None:
                        try:
                            dest = addr if unicast else (MDNS_ADDR, MDNS_PORT)
                            self.sock.sendto(pkt, dest)
                        except Exception:
                            pass
            if self.sock is None:
                return
            if n >= 4:
                await sleep_ms(0)
            else:
                await wait_readable(self.sock, 1000)
