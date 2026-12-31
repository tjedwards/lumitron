"""
Lumitron -- UDP Receiver (port 5011) + Standalone On-Device RSS Fetcher for Marquee.
"""

import asyncio
import gc
import socket
import ssl
import time

DEFAULT_UDP_PORT = 5011
STREAM_VERSION = b"1"
MAX_PACKET = 1400
MAX_DRAIN = 8
MAX_ITEMS = 32
MAX_TEXT = 160
MAX_PARTS = 8
KINDS = "wfanis"

IS_MP = hasattr(time, "ticks_ms")
sleep_ms = getattr(asyncio, "sleep_ms", lambda ms: asyncio.sleep(ms / 1000.0))

NEWS_FEEDS = {
    "bbc": ("BBC", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    "npr": ("NPR", "https://feeds.npr.org/1001/rss.xml"),
    "guardian": ("Guardian", "https://www.theguardian.com/world/rss"),
    "aljazeera": ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml"),
    "nyt": ("NYT", "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml"),
    "cnbc": ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    "ars": ("Ars", "https://feeds.arstechnica.com/arstechnica/index"),
    "verge": ("Verge", "https://www.theverge.com/rss/index.xml"),
    "wired": ("Wired", "https://www.wired.com/feed/rss"),
    "science": ("Science", "https://www.sciencedaily.com/rss/top/science.xml"),
    "espn": ("ESPN", "https://www.espn.com/espn/rss/news"),
    "hn": ("HN", "https://news.ycombinator.com/rss"),
}

_ENT = {
    "amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'",
    "nbsp": " ", "ndash": "-", "mdash": " - ", "rsquo": "'",
    "lsquo": "'", "rdquo": '"', "ldquo": '"', "hellip": "...",
}


def _ticks_ms():
    return time.ticks_ms() if IS_MP else int(time.time() * 1000)


def _tdiff(a, b):
    d = (a - b) & 0x3FFFFFFF
    return d - 0x40000000 if d >= 0x20000000 else d


def _item(line):
    try:
        if line.endswith(b"\r"):
            line = line[:-1]
        f = line.split(b" ", 3)
        if len(f) != 4 or len(f[0]) != 1 or len(f[1]) != 1:
            return None
        k = chr(f[0][0])
        if k not in KINDS or not 48 <= f[1][0] <= 57:
            return None
        ttl = int(f[2])
        t = f[3][:MAX_TEXT]
        if not 1 <= ttl <= 86400 or not t:
            return None
        for c in t:
            if c < 32 or c > 126:
                return None
        return (k, f[1][0] - 48, ttl, t.decode())
    except Exception:
        return None


def parse(data):
    try:
        if not data or data[0] != 81:
            return None
        lines = data.split(b"\n")
        h = lines[0].split()
        if len(h) < 5 or h[0] != b"Q" or h[1] != STREAM_VERSION:
            return None
        sid, part, parts = int(h[2]), int(h[3]), int(h[4])
    except Exception:
        return None
    body = []
    for ln in lines[1:]:
        if ln.strip():
            body.append(ln)
    if parts == 0:
        return ("clear",) if (part == 0 and not body and 0 <= sid <= 65535) else None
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
    out = {}
    for tok in text.split():
        k, eq, v = tok.partition("=")
        if eq and k:
            out[k] = v
    return out


def parse_url(url):
    if not isinstance(url, str):
        return None
    u = url.strip()
    i = u.find("://")
    if i <= 0:
        return None
    sc = u[:i].lower()
    if sc not in ("http", "https"):
        return None
    r = u[i + 3:].split("#", 1)[0]
    s, q = r.find("/"), r.find("?")
    if s < 0 or (0 <= q < s):
        hp, path = (r[:q], "/" + r[q:]) if q >= 0 else (r, "/")
    else:
        hp, path = r[:s], r[s:]
    if not hp or "@" in hp or " " in r or "\r" in r or "\n" in r:
        return None
    port = 443 if sc == "https" else 80
    if ":" in hp:
        host, _, ps = hp.rpartition(":")
        if not host or not ps.isdigit() or not 1 <= int(ps) <= 65535:
            return None
        port = int(ps)
    else:
        host = hp
    return (sc, host, port, path) if host else None


def split_feed_urls(raw):
    if not isinstance(raw, str) or not raw:
        return []
    out = []
    for tok in raw.replace("|", " ").split():
        u = tok.strip("<>\"',;")
        if u[:7].lower() == "feed://":
            u = "https://" + u[7:]
        if parse_url(u) and u not in out:
            out.append(u)
            if len(out) >= 4:
                break
    return out


def _trim(s, mx):
    if mx <= 0:
        return ""
    if len(s) <= mx:
        return s
    if mx <= 3:
        return s[:mx]
    c = s[:mx - 3]
    lo = c.rfind("{")
    if lo > c.rfind("}"):
        c = c[:lo]
    sp = c.rfind(" ")
    if sp > 0:
        c = c[:sp]
    c = c.rstrip(" ,;:-.")
    if not c:
        c = s[:mx - 3].rstrip()
        lo = c.rfind("{")
        if lo > c.rfind("}"):
            c = c[:lo].rstrip()
    return c + "..."


def clean_title(raw, max_len=150):
    if not raw:
        return ""
    s = raw.replace("<![CDATA[", "").replace("]]>", "")
    if "&" in s:
        out, i, n = [], 0, len(s)
        while i < n:
            j = s.find("&", i)
            if j < 0:
                out.append(s[i:])
                break
            out.append(s[i:j])
            k = s.find(";", j + 1, j + 12)
            v = None
            if k > j + 1:
                e = s[j + 1:k]
                v = _ENT.get(e.lower())
                if v is None and e[0] == "#":
                    try:
                        cp = int(e[2:], 16) if len(e) > 2 and e[1] in "xX" else int(e[1:])
                        if 0 < cp <= 0x10FFFF:
                            v = chr(cp)
                    except ValueError:
                        pass
            if v is not None:
                out.append(v)
                i = k + 1
            else:
                out.append("&")
                i = j + 1
        s = "".join(out)
    if "<" in s:
        out, i, n = [], 0, len(s)
        while i < n:
            j = s.find("<", i)
            if j < 0:
                out.append(s[i:])
                break
            out.append(s[i:j])
            k = s.find(">", j + 1)
            if k > j + 1 and (s[j + 1].isalpha() or s[j + 1] in "/!?"):
                i = k + 1
            else:
                out.append("<")
                i = j + 1
        s = "".join(out)
    s = s.replace("{deg}", "\x01").replace("{dot}", "\x02")
    out = []
    for ch in s:
        o = ord(ch)
        if 32 <= o <= 126:
            if ch not in "{}":
                out.append(ch)
        elif ch in "\x01\x02":
            out.append(ch)
        elif ch in "\t\r\n\u00a0":
            out.append(" ")
        elif o in (0x2018, 0x2019):
            out.append("'")
        elif o in (0x201C, 0x201D):
            out.append('"')
        elif 0x2010 <= o <= 0x2013 or o == 0x2212:
            out.append("-")
        elif o in (0x2014, 0x2015):
            out.append(" - ")
        elif o == 0x2026:
            out.append("...")
        elif o == 0xB0:
            out.append("\x01")
        elif o in (0x2022, 0xB7):
            out.append("\x02")
    s = " ".join("".join(out).split()).replace("\x01", "{deg}").replace("\x02", "{dot}")
    return _trim(s, max_len)


class RssParser:
    def __init__(self, limit=8):
        self.limit = limit
        self.feed_title = ""
        self.titles = []
        self._seen = set()
        self.done = limit <= 0
        self._buf = ""
        self._skip = ""
        self._in_t = False
        self._t = ""
        self._seen_i = False
        self._in_i = False
        self._got_t = False

    def feed(self, text):
        if self.done or not text:
            return
        self._buf += text
        while not self.done and self._buf:
            b = self._buf
            if self._skip:
                m = self._skip
                k = b.find(m)
                if k < 0:
                    self._buf = b[-(len(m) - 1):] if len(m) > 1 else ""
                    return
                self._buf = b[k + len(m):]
                self._skip = ""
            elif self._in_t:
                k = b.lower().find("</title")
                if k < 0:
                    if len(b) > 7:
                        self._t = (self._t + b[:-7])[:600]
                        self._buf = b[-7:]
                    return
                if k + 7 >= len(b):
                    self._t = (self._t + b[:k])[:600]
                    self._buf = b[k:]
                    return
                if b[k + 7] not in " \t\r\n>":
                    self._t = (self._t + b[:k + 7])[:600]
                    self._buf = b[k + 7:]
                    continue
                gt = b.find(">", k + 7)
                if gt < 0:
                    self._t = (self._t + b[:k])[:600]
                    self._buf = b[k:] if len(b) - k <= 1024 else ""
                    return
                txt = clean_title((self._t + b[:k])[:600])
                self._buf, self._in_t, self._t = b[gt + 1:], False, ""
                if txt:
                    if not self._seen_i:
                        if not self.feed_title:
                            self.feed_title = txt
                    elif self._in_i and not self._got_t:
                        self._got_t = True
                        key = txt.lower()
                        if key not in self._seen:
                            self._seen.add(key)
                            self.titles.append(txt)
                            if len(self.titles) >= self.limit:
                                self.done = True
                                self._buf = ""
                                return
            else:
                lt = b.find("<")
                if lt < 0:
                    self._buf = ""
                    return
                if lt > 0:
                    b = self._buf = b[lt:]
                if len(b) < 9 and "<![CDATA[".startswith(b):
                    return
                if b.startswith("<![CDATA["):
                    self._buf, self._skip = b[9:], "]]>"
                    continue
                if len(b) < 4 and "<!--".startswith(b):
                    return
                if b.startswith("<!--"):
                    self._buf, self._skip = b[4:], "-->"
                    continue
                gt = b.find(">")
                if gt < 0:
                    if len(b) > 1024:
                        self._buf, self._skip = "", ">"
                    return
                tag = b[1:gt].strip()
                self._buf = b[gt + 1:]
                if not tag:
                    continue
                sc = tag.endswith("/")
                name = tag.rstrip("/").split(None, 1)[0].split("/", 1)[0].lower() if tag[0] != "/" else ("/" + tag[1:].split(None, 1)[0].lower())
                if name in ("item", "entry") and not sc:
                    self._seen_i = self._in_i = True
                    self._got_t = False
                elif name in ("/item", "/entry"):
                    self._in_i = False
                elif name == "title" and not sc and ((not self._seen_i and not self.feed_title) or (self._in_i and not self._got_t)):
                    self._in_t = True
                    self._t = ""


def _utf8_split(b):
    n = len(b)
    for k in range(1, min(4, n) + 1):
        c = b[n - k]
        if c < 0x80:
            return b, b""
        if c >= 0xC0:
            need = 2 if c < 0xE0 else (3 if c < 0xF0 else 4)
            return (b[:n - k], b[n - k:]) if k < need else (b, b"")
    return b, b""


async def _rd(coro, dl):
    rem = _tdiff(dl, _ticks_ms())
    if rem <= 0:
        raise OSError("timeout")
    ms = 10000 if rem > 10000 else rem
    if hasattr(asyncio, "wait_for_ms"):
        return await asyncio.wait_for_ms(coro, ms)
    return await asyncio.wait_for(coro, ms / 1000.0)


def _dec(b):
    try:
        return b.decode("utf-8")
    except Exception:
        return "".join(chr(c) for c in b if c < 128)


def _feed_b(parser, carry, data):
    if not data:
        return carry
    out, carry = _utf8_split(carry + data)
    if out:
        parser.feed(_dec(out))
    return carry


async def fetch_rss_async(url, limit=8, opener=None):
    dl = _ticks_ms() + 20000
    cur = url
    for redir in range(4):
        p = parse_url(cur)
        if p is None:
            raise ValueError("bad url")
        sc, host, port, path = p
        hh = host if port == (443 if sc == "https" else 80) else "%s:%d" % (host, port)
        w = None
        try:
            if opener is not None:
                r, w = await _rd(opener(sc, host, port), dl)
            elif sc == "https":
                if IS_MP:
                    gc.collect()
                    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                    ctx.verify_mode = ssl.CERT_NONE
                else:
                    ctx = True
                r, w = await _rd(asyncio.open_connection(host, port, ssl=ctx, server_hostname=host), dl)
            else:
                r, w = await _rd(asyncio.open_connection(host, port), dl)

            w.write(("GET %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: lumitron/1\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n" % (path, hh)).encode())
            await _rd(w.drain(), dl)

            sp = (await _rd(r.readline(), dl)).split(None, 2)
            if len(sp) < 2:
                raise OSError("bad status")
            st = int(sp[1])
            hdrs = {}
            for _ in range(64):
                hl = await _rd(r.readline(), dl)
                if not hl or hl in (b"\r\n", b"\n"):
                    break
                k, sep, v = _dec(hl).partition(":")
                if sep:
                    kl = k.strip().lower()
                    if kl in ("location", "transfer-encoding", "content-encoding"):
                        hdrs[kl] = v.strip()

            if st in (301, 302, 303, 307, 308):
                loc = hdrs.get("location", "").strip()
                if redir >= 3 or not loc:
                    raise ValueError("redirect")
                if loc.startswith("//"):
                    cur = sc + ":" + loc
                elif "://" in loc[:10]:
                    cur = loc
                elif loc.startswith("/"):
                    cur = "%s://%s%s" % (sc, hh, loc)
                else:
                    cur = "%s://%s%s/%s" % (sc, hh, path.rsplit("/", 1)[0], loc)
                continue
            if st != 200:
                raise OSError("HTTP %d" % st)

            chunked = "chunked" in hdrs.get("transfer-encoding", "").lower()
            ce = hdrs.get("content-encoding", "").lower()
            is_gz, is_df = "gzip" in ce, "deflate" in ce
            parser = RssParser(limit=limit)
            carry = b""
            total = rem = 0
            dec = gz_buf = None
            first = True
            while not parser.done and total < 262144:
                if chunked:
                    if rem == 0:
                        ln = await _rd(r.readline(), dl)
                        if not ln:
                            break
                        szs = ln.split(b";", 1)[0].strip()
                        if not szs:
                            continue
                        rem = int(szs, 16)
                        if rem == 0:
                            break
                    ch = await _rd(r.read(1024 if rem > 1024 else rem), dl)
                    if not ch:
                        break
                    rem -= len(ch)
                    if rem == 0:
                        await _rd(r.readline(), dl)
                else:
                    ch = await _rd(r.read(1024), dl)
                    if not ch:
                        break
                total += len(ch)
                if first:
                    first = False
                    if not is_gz and not is_df and ch[:2] == b"\x1f\x8b":
                        is_gz = True
                    if is_gz or is_df:
                        try:
                            import zlib
                            dec = zlib.decompressobj(47 if is_gz else 15)
                        except ImportError:
                            gz_buf = bytearray()
                if gz_buf is not None:
                    gz_buf.extend(ch)
                elif dec is not None:
                    try:
                        carry = _feed_b(parser, carry, dec.decompress(ch))
                    except Exception:
                        if not is_df:
                            raise
                        import zlib
                        dec = zlib.decompressobj(-15)
                        carry = _feed_b(parser, carry, dec.decompress(ch))
                else:
                    carry = _feed_b(parser, carry, ch)
                await sleep_ms(0)

            if gz_buf is not None and not parser.done:
                import deflate, io
                with deflate.DeflateIO(io.BytesIO(gz_buf), deflate.GZIP if is_gz else deflate.AUTO) as dz:
                    while not parser.done:
                        d = dz.read(1024)
                        if not d:
                            break
                        carry = _feed_b(parser, carry, d)
                        await sleep_ms(0)
            elif dec is not None and not parser.done:
                carry = _feed_b(parser, carry, dec.flush())
            if carry and not parser.done:
                parser.feed(_dec(carry))
            return (parser.feed_title, parser.titles)
        finally:
            if w is not None:
                try:
                    w.close()
                    if hasattr(w, "wait_closed"):
                        await w.wait_closed()
                except Exception:
                    pass
    raise ValueError("redirect")


async def fetch_news_async(news_src, feed_url="", opener=None):
    src = news_src.strip().lower() if isinstance(news_src, str) else "off"
    if src in NEWS_FEEDS:
        lbl, url = NEWS_FEEDS[src]
        _, titles = await fetch_rss_async(url, limit=8, opener=opener)
        out = []
        for t in titles:
            out.append(_trim("%s: %s" % (lbl, t), 150))
        return out
    if src != "custom":
        return []
    urls = split_feed_urls(feed_url)
    if not urls:
        return []
    if len(urls) == 1:
        _, titles = await fetch_rss_async(urls[0], limit=8, opener=opener)
        out = []
        for t in titles:
            out.append(_trim(t, 150))
        return out
    per, err, mx = [], None, 0
    for u in urls:
        try:
            ft, titles = await fetch_rss_async(u, limit=6, opener=opener)
            lbl = ft or ""
            for sep in (" -- ", " - ", " | ", ": "):
                if sep in lbl:
                    lbl = lbl.split(sep, 1)[0].strip()
                    break
            if not lbl:
                ps = []
                for x in parse_url(u)[1].split("."):
                    if x not in ("www", "feeds", "feed", "rss", "m"):
                        ps.append(x)
                lbl = ps[-2] if len(ps) >= 2 else (ps[0] if ps else "")
                lbl = lbl[:1].upper() + lbl[1:]
            lbl = lbl[:14].rstrip()
            its = []
            for t in titles:
                its.append(_trim("%s: %s" % (lbl, t) if lbl else t, 150))
            if its:
                per.append(its)
                if len(its) > mx:
                    mx = len(its)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            err = e
    if not per:
        if err is not None:
            raise err
        return []
    out = []
    for i in range(mx):
        for x in per:
            if i < len(x):
                out.append(x[i])
                if len(out) >= 12:
                    return out
    return out


def _want_rss(ns, fu):
    return (ns in NEWS_FEEDS) or (ns == "custom" and bool(split_feed_urls(fu)))


class MarqueeReceiver:
    _rss_feed = ()
    _rss_task = None
    _rss_wake = None
    _news = "off"
    _feed_url = ""

    def __init__(self, port=DEFAULT_UDP_PORT, fetcher=None, wifi_ok=None,
                 grace_ms=5000, refresh_ms=600000, retry_ms=60000):
        self.port = int(port)
        self.sock = None
        self.packets_received = self.version = self.set_id = 0
        self.feed = []
        self.last_ms = None
        self._pend_id = self._pend_total = 0
        self._pend = {}
        self._fetcher = fetcher or fetch_news_async
        self._wifi_ok = wifi_ok
        self._grace_ms = int(grace_ms)
        self._refresh_ms = int(refresh_ms)
        self._retry_ms = int(retry_ms)
        self._news = "off"
        self._feed_url = ""
        self._rss_feed = []
        self._rss_task = self._rss_wake = self._rss_err = None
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

    def _start_rss(self):
        coro = self._rss_loop()
        try:
            self._rss_wake = asyncio.Event()
            self._rss_task = asyncio.create_task(coro)
        except RuntimeError:
            coro.close()
            self._rss_task = None

    def configure(self, news, feed_url=""):
        ns = (news.strip().lower() if isinstance(news, str) else "") or "off"
        fu = feed_url.strip() if isinstance(feed_url, str) else ""
        want = _want_rss(ns, fu)
        if ns == self._news and fu == self._feed_url:
            if self._rss_task is None and want:
                self._start_rss()
            return
        self._news, self._feed_url, self._rss_err = ns, fu, None
        if self._rss_feed:
            self._rss_feed = []
            self.version += 1
        if not want:
            t, self._rss_task = self._rss_task, None
            if t is not None:
                t.cancel()
        elif self._rss_task is not None:
            if self._rss_wake is not None:
                self._rss_wake.set()
        else:
            self._start_rss()

    async def _wait_wake(self, ms):
        ev = self._rss_wake
        if ev is None:
            await sleep_ms(ms)
            return
        if not ev.is_set():
            try:
                if hasattr(asyncio, "wait_for_ms"):
                    await asyncio.wait_for_ms(ev.wait(), int(ms))
                else:
                    await asyncio.wait_for(ev.wait(), ms / 1000.0)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
        ev.clear()

    async def _rss_loop(self):
        bo = self._retry_ms
        try:
            if self.last_ms is None and self._grace_ms > 0:
                await self._wait_wake(self._grace_ms)
            while True:
                ns, fu = self._news, self._feed_url
                if not _want_rss(ns, fu):
                    return
                if self._wifi_ok is not None:
                    w_ok = bool(self._wifi_ok())
                elif IS_MP:
                    try:
                        import network
                        w_ok = network.WLAN(network.STA_IF).isconnected()
                    except Exception:
                        w_ok = False
                else:
                    w_ok = True
                if self.is_live() or not w_ok:
                    await self._wait_wake(5000)
                    continue
                if self._rss_wake is not None:
                    self._rss_wake.clear()
                try:
                    hs = await self._fetcher(ns, fu)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    msg = "%s: %s" % (ns, e)
                    if msg != self._rss_err:
                        self._rss_err = msg
                        print("[lumitron_marquee_link] rss %s" % msg)
                    await self._wait_wake(bo)
                    bo = self._retry_ms if (self._news != ns or self._feed_url != fu) else min(bo * 2, 300000)
                    continue
                if self._news != ns or self._feed_url != fu:
                    bo = self._retry_ms
                    continue
                if not self.is_live():
                    now = _ticks_ms()
                    old = []
                    for f in self._rss_feed:
                        old.append(f[2])
                    nf, nt = [], []
                    for t in hs:
                        if t:
                            s = t[:MAX_TEXT]
                            nf.append(["n", 0, s, now + 21600000])
                            nt.append(s)
                    self._rss_feed = nf
                    if nt != old:
                        self.version += 1
                self._rss_err = None
                bo = self._retry_ms
                await self._wait_wake(self._refresh_ms)
        except asyncio.CancelledError:
            pass
        finally:
            if hasattr(asyncio, "current_task") and self._rss_task is asyncio.current_task():
                self._rss_task = None

    def apply(self, msg, now_ms):
        if msg is None:
            return False
        if msg[0] == "clear":
            self._pend_id = 0
            self._pend = {}
            had = bool(self.feed or self._rss_feed)
            self.feed = []
            self._rss_feed = []
            self.set_id = 0
            if had:
                self.version += 1
            return had
        _, sid, part, parts, items = msg
        if sid != self._pend_id or parts != self._pend_total:
            self._pend_id, self._pend_total, self._pend = sid, parts, {}
        self._pend[part] = items
        if len(self._pend) < parts:
            return False
        flat = []
        for p in range(parts):
            flat.extend(self._pend.get(p, ()))
        flat = flat[:MAX_ITEMS]
        self._pend = {}
        self._pend_id = self._pend_total = 0
        old, new, nf = [], [], []
        for f in self.feed:
            old.append((f[0], f[1], f[2]))
        for k, p, ttl, t in flat:
            new.append((k, p, t))
            nf.append([k, p, t, now_ms + ttl * 1000])
        had_rss = bool(self._rss_feed)
        self._rss_feed = []
        self.feed = nf
        self.set_id = sid
        if old != new or had_rss:
            self.version += 1
            return True
        return False

    def expire(self, now_ms):
        ch = False
        for attr in ("feed", "_rss_feed"):
            cur = getattr(self, attr)
            if cur:
                k = []
                for f in cur:
                    if _tdiff(f[3], now_ms) > 0:
                        k.append(f)
                if len(k) != len(cur):
                    setattr(self, attr, k)
                    ch = True
        if ch:
            self.version += 1
        return ch

    def poll(self, now_ms=None):
        if now_ms is None:
            now_ms = _ticks_ms()
        ch = False
        sock = self.sock
        if sock is not None:
            for _ in range(MAX_DRAIN):
                try:
                    data, addr = sock.recvfrom(MAX_PACKET)
                except OSError:
                    break
                if not data:
                    continue
                if data[0] == 66 and data.startswith(b"BPING"):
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
                        ch = True
        if (self.feed or self._rss_feed) and self.expire(now_ms):
            ch = True
        return ch

    def items(self, now_ms=None):
        if now_ms is None:
            now_ms = _ticks_ms()
        rss = []
        if not self.is_live(now_ms):
            for f in self._rss_feed:
                if _tdiff(f[3], now_ms) > 0:
                    rss.append((f[0], f[1], f[2]))
        out = []
        for f in self.feed:
            if (not rss or f[0] != "n") and _tdiff(f[3], now_ms) > 0:
                out.append((f[0], f[1], f[2]))
        if rss:
            out.extend(rss)
        out.sort(key=lambda t: -t[1])
        return out

    def is_live(self, now_ms=None):
        if self.last_ms is None:
            return False
        if now_ms is None:
            now_ms = _ticks_ms()
        return _tdiff(now_ms, self.last_ms) < 60000

    def close(self):
        t, self._rss_task = self._rss_task, None
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
