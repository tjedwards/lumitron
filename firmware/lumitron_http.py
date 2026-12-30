"""
lumitron_http.py -- Minimal async HTTP/1.1 remote server for phone control on LAN (port 80).

Designed for low RAM and flash on ESP32-S3-Zero:
  - Streams the gzipped single-file UI from `lumitron_web_ui.mpy` on demand and immediately
    unloads it from `sys.modules` + `gc.collect()` (0 B resident RAM); ETag = firmware version
    gives instant `304 Not Modified` on repeat opens.
  - Reuses Control / Coordinator methods directly; does NOT touch `Control.last_pc_ms` so the
    status LED accurately shows standalone (`ok`) vs PC-connected (`ok_pc`).
  - Auth: same `control_token` as UDP 5007 / TCP 5008 via `X-Lumitron-Token` (or Bearer), paired
    either by QR code from Lumitron Manager (`#t=<token>`) or a 4-digit PIN displayed on the
    panel (`ov_pin.py`, 60 s expiry, rate-limited).
"""

import gc
import json
import os
import sys

import lumitron_control
import lumitron_mdns
from lumitron_run import asyncio, sleep_ms, ticks_add, ticks_diff, ticks_ms

HTTP_PORT = 80
MAX_CLIENTS = 4
TIMEOUT_S = 5
MAX_HEADER_BYTES = 1536
MAX_BODY_BYTES = 16384
CHUNK = 1024

PIN_TTL_MS = 60000
PIN_MAX_TRIES = 5
PIN_COOLDOWN_MS = 10000

_STATUS = {
    200: "OK",
    304: "Not Modified",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    413: "Payload Too Large",
    429: "Too Many Requests",
    500: "Internal Server Error",
    503: "Service Unavailable",
}


def _const_eq(a, b):
    if not isinstance(a, str) or not isinstance(b, str) or len(a) != len(b):
        return False
    diff = 0
    for x, y in zip(a, b):
        diff |= ord(x) ^ ord(y)
    return diff == 0


def _merge_patch(dst, src):
    """Recursive dict merge (RFC 7396-like): dicts merge recursively, None deletes keys (except
    brightness/hdr/clock inside scenes.<name> where None means 'use global default'), scalars replace."""
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge_patch(dst[k], v)
        elif v is None:
            dst.pop(k, None)
        else:
            dst[k] = v


def _rand_pin():
    try:
        n = int.from_bytes(os.urandom(2), "big") % 10000
    except Exception:
        import random
        n = random.getrandbits(14) % 10000
    return "%04d" % n


class PinAuth:
    """Short-lived 4-digit pairing PIN displayed on the panel (one active at a time)."""

    def __init__(self, coord):
        self.coord = coord
        self.pin = None
        self.until = 0
        self.tries = 0
        self.cooldown_until = 0

    def tick(self, now=None):
        if self.pin is None:
            return
        now = ticks_ms() if now is None else now
        if ticks_diff(now, self.until) >= 0:
            self.cancel()

    def active(self, now=None):
        self.tick(now)
        return self.pin is not None

    def start(self, now=None):
        now = ticks_ms() if now is None else now
        self.tick(now)
        if self.cooldown_until and ticks_diff(now, self.cooldown_until) < 0:
            wait = max(1, (ticks_diff(self.cooldown_until, now) + 999) // 1000)
            return 429, {"ok": False, "error": "too many tries, wait %ds" % wait}
        self.cooldown_until = 0
        self.pin = _rand_pin()
        self.tries = 0
        self.until = ticks_add(now, PIN_TTL_MS)
        self.coord.set_pin_overlay(self.pin)
        return 200, {"ok": True, "ttl_s": PIN_TTL_MS // 1000}

    def verify(self, guess, token, now=None):
        now = ticks_ms() if now is None else now
        self.tick(now)
        if self.pin is None:
            return 400, {"ok": False, "error": "no active pin"}
        if not isinstance(guess, str):
            return 400, {"ok": False, "error": "pin must be 4 digits"}
        guess = guess.strip()
        if _const_eq(guess, self.pin):
            self.cancel()
            return 200, {"ok": True, "token": token}
        self.tries += 1
        left = PIN_MAX_TRIES - self.tries
        if left <= 0:
            self.cancel()
            self.cooldown_until = ticks_add(now, PIN_COOLDOWN_MS)
            return 429, {"ok": False, "error": "too many wrong tries"}
        return 403, {"ok": False, "error": "wrong pin", "tries_left": left}

    def cancel(self):
        if self.pin is not None:
            self.pin = None
            self.tries = 0
            self.coord.set_pin_overlay(None)


class HttpServer:
    def __init__(self, coord, port=HTTP_PORT):
        self.coord = coord
        self.port = port
        self.server = None
        self.pin = PinAuth(coord)
        self._busy = 0
        self._pin_task = None
        self._ui_etag = None

    async def start(self):
        try:
            self.server = await asyncio.start_server(self._client, "0.0.0.0", self.port)
            self._pin_task = asyncio.create_task(self._pin_loop())
            print("[http] listening on :%d (%s.local)" % (self.port, self._hostname()))
        except Exception as e:
            print("[http] TCP :%d unavailable: %s" % (self.port, e))

    def close(self):
        self.pin.cancel()
        if self._pin_task is not None:
            self._pin_task.cancel()
            self._pin_task = None
        if self.server is not None:
            try:
                self.server.close()
            except Exception:
                pass
            self.server = None

    async def _pin_loop(self):
        while self.server is not None:
            if self.pin.pin is not None:
                self.pin.tick()
            await sleep_ms(1000)

    def _hostname(self):
        m = getattr(self.coord, "mdns", None)
        return m.hostname if m is not None else lumitron_mdns.hostname_for(self.coord.cfg)

    def _version(self):
        ota = self.coord.ota
        return ota.version if ota is not None else "dev"

    def _auth_ok(self, headers):
        tok = lumitron_control.TOKEN
        if not tok:
            return True
        got = headers.get("x-lumitron-token")
        if not got:
            auth = headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                got = auth[7:].strip()
        return _const_eq(got or "", tok)

    async def _read_request(self, reader):
        buf = b""
        while b"\r\n\r\n" not in buf:
            if len(buf) > MAX_HEADER_BYTES:
                return None, None, None, None, 413
            chunk = await asyncio.wait_for(reader.read(512), TIMEOUT_S)
            if not chunk:
                return None, None, None, None, 400
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1)
        lines = head.decode("utf-8", "ignore").split("\r\n")
        if not lines:
            return None, None, None, None, 400
        parts = lines[0].split(" ")
        if len(parts) < 2:
            return None, None, None, None, 400
        method = parts[0].upper()
        path = parts[1].split("?", 1)[0]
        headers = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        clen = 0
        if "content-length" in headers:
            try:
                clen = int(headers["content-length"])
            except ValueError:
                return None, None, None, None, 400
            if clen < 0 or clen > MAX_BODY_BYTES:
                return None, None, None, None, 413
        body = rest[:clen]
        while len(body) < clen:
            chunk = await asyncio.wait_for(reader.read(min(512, clen - len(body))), TIMEOUT_S)
            if not chunk:
                return None, None, None, None, 400
            body += chunk
        return method, path, headers, body, 200

    async def _send(self, writer, code, body=b"", ctype="application/json", extra_hdrs=()):
        reason = _STATUS.get(code, "OK")
        hdrs = [
            "HTTP/1.1 %d %s" % (code, reason),
            "Content-Type: %s" % ctype,
            "Content-Length: %d" % len(body),
            "Connection: close",
        ]
        hdrs.extend(extra_hdrs)
        writer.write(("\r\n".join(hdrs) + "\r\n\r\n").encode())
        if body:
            for i in range(0, len(body), CHUNK):
                writer.write(body[i:i + CHUNK])
                await asyncio.wait_for(writer.drain(), TIMEOUT_S)
        else:
            await asyncio.wait_for(writer.drain(), TIMEOUT_S)

    async def _send_json(self, writer, code, obj):
        await self._send(
            writer, code, json.dumps(obj).encode(),
            "application/json", ("Cache-Control: no-store",),
        )

    async def _serve_ui(self, writer, headers):
        if self._ui_etag is not None and headers.get("if-none-match") == self._ui_etag:
            await self._send(writer, 304, b"", "text/html; charset=utf-8",
                             ("ETag: " + self._ui_etag, "Cache-Control: no-cache"))
            return
        data = None
        try:
            import lumitron_web_ui
            tag = getattr(lumitron_web_ui, "HTML_TAG", self._version())
            self._ui_etag = '"%s-%s"' % (self._version(), tag)
            if headers.get("if-none-match") == self._ui_etag:
                sys.modules.pop("lumitron_web_ui", None)
                await self._send(writer, 304, b"", "text/html; charset=utf-8",
                                 ("ETag: " + self._ui_etag, "Cache-Control: no-cache"))
                return
            data = lumitron_web_ui.HTML_GZ
            sys.modules.pop("lumitron_web_ui", None)
            await self._send(
                writer, 200, data, "text/html; charset=utf-8",
                ("Content-Encoding: gzip", "ETag: " + self._ui_etag, "Cache-Control: no-cache"),
            )
        finally:
            data = None
            sys.modules.pop("lumitron_web_ui", None)
            gc.collect()

    def _info(self):
        cfg = self.coord.cfg
        return {
            "ok": True,
            "name": cfg.get("name") or self._hostname(),
            "hostname": self._hostname() + ".local",
            "device_id": cfg.get("device_id"),
            "cols": cfg["cols"],
            "rows": cfg["rows"],
            "version": self._version(),
            "auth_required": bool(lumitron_control.TOKEN),
            "pin_active": self.pin.active(),
        }

    def _state(self):
        ctl = self.coord.control
        st = ctl.state() if ctl is not None else {}
        st["ok"] = True
        st["pc_connected"] = self.coord.pc_connected()
        st["lease"] = self.coord.lease_info()
        st["phone_override"] = self.coord.phone_override
        st["hostname"] = self._hostname() + ".local"
        st["name"] = self.coord.cfg.get("name") or self._hostname()
        return st

    def _patch_config(self, patch):
        """Merge a partial phone edit into persisted lumitron.json without ever dropping
        base panel settings (orientation, status_led, fade_ms, untouched scenes, etc.)."""
        if not isinstance(patch, dict):
            raise ValueError("patch must be an object")
        doc, _ = self.coord.read_config_doc()
        doc = json.loads(json.dumps(doc))  # deep copy in MicroPython
        _merge_patch(doc, patch)
        h = self.coord.write_config_doc(doc)
        return doc, h

    def _persist_selection(self, scene, params=None):
        doc, _ = self.coord.read_config_doc()
        doc = dict(doc)
        sel = dict(doc.get("selection")) if isinstance(doc.get("selection"), dict) else {}
        sel["scene"] = scene
        doc["selection"] = sel
        if isinstance(params, dict) and params:
            sc_map = dict(doc.get("scenes")) if isinstance(doc.get("scenes"), dict) else {}
            sc_ent = dict(sc_map.get(scene)) if isinstance(sc_map.get(scene), dict) else {}
            sc_p = dict(sc_ent.get("params")) if isinstance(sc_ent.get("params"), dict) else {}
            sc_p.update(params)
            sc_ent["params"] = sc_p
            sc_map[scene] = sc_ent
            doc["scenes"] = sc_map
        return self.coord.write_config_doc(doc)

    def _persist_overlay(self, name, show, cfg):
        doc, _ = self.coord.read_config_doc()
        doc = dict(doc)
        sel = dict(doc.get("selection")) if isinstance(doc.get("selection"), dict) else {}
        ovs = dict(sel.get("overlays")) if isinstance(sel.get("overlays"), dict) else {}
        cur = ovs.get(name)
        if show is False:
            ovs[name] = False
        elif isinstance(cfg, dict):
            base = dict(cur) if isinstance(cur, dict) else {}
            base.update(cfg)
            ovs[name] = base
        elif show is True:
            ovs[name] = cur if isinstance(cur, dict) else {}
        sel["overlays"] = ovs
        doc["selection"] = sel
        return self.coord.write_config_doc(doc)

    def _handle_cmd(self, req):
        if not isinstance(req, dict):
            return 400, {"ok": False, "error": "request must be an object"}
        cmd = req.get("cmd")
        c = self.coord
        if cmd == "play":
            scene = req.get("scene")
            params = req.get("params")
            if params is not None and not isinstance(params, dict):
                return 400, {"ok": False, "error": "params must be an object"}
            if req.get("override"):
                c.set_phone_override(True)
            if req.get("persist", True):
                h = self._persist_selection(scene, params)
                return 200, {"ok": True, "scene": scene, "hash": h}
            err = c.request_scene(scene, None, params)
            if err:
                return 400, {"ok": False, "error": err}
            return 200, {"ok": True, "scene": scene}
        if cmd == "dim":
            if req.get("override"):
                c.set_phone_override(True)
            lv = req.get("level")
            if lv is not None:
                lv = max(0.0, min(1.0, float(lv)))
            fade = max(0, int(req.get("fade_ms", 400)))
            err = c.set_dim(lv, fade, None)
            if err:
                return 400, {"ok": False, "error": err}
            return 200, {"ok": True, "dim": lv}
        if cmd == "override":
            c.set_phone_override(bool(req.get("active", True)))
            return 200, {"ok": True, "phone_override": c.phone_override, "lease": c.lease_info()}
        if cmd == "release":
            rel = c.request_release()
            return 200, {"ok": True, "released": rel}
        if cmd == "overlay":
            name = req.get("name")
            if name not in ("clock", "marquee"):
                return 400, {"ok": False, "error": "unknown overlay"}
            show = req.get("show")
            cfg = req.get("cfg")
            if req.get("persist", True):
                h = self._persist_overlay(name, show, cfg)
                return 200, {"ok": True, "hash": h}
            if not c.set_overlay(name, show, cfg, None):
                return 400, {"ok": False, "error": "overlay not available"}
            return 200, {"ok": True}
        if cmd == "picture":
            ctl = c.control
            if ctl is None:
                return 503, {"ok": False, "error": "control unavailable"}
            res = ctl.cmd_picture(req)
            res["ok"] = True
            return 200, res
        return 400, {"ok": False, "error": "unknown cmd"}

    async def _route(self, writer, method, path, headers, body):
        if path in ("/", "/index.html"):
            if method != "GET":
                await self._send_json(writer, 405, {"ok": False, "error": "method not allowed"})
                return
            await self._serve_ui(writer, headers)
            return
        if path == "/api/info" and method == "GET":
            await self._send_json(writer, 200, self._info())
            return
        if path == "/api/pair/start" and method == "POST":
            if not lumitron_control.TOKEN:
                await self._send_json(writer, 200, {"ok": True, "auth_required": False, "token": ""})
                return
            code, res = self.pin.start()
            await self._send_json(writer, code, res)
            return
        if path == "/api/pair/verify" and method == "POST":
            try:
                req = json.loads(body) if body else {}
            except Exception:
                await self._send_json(writer, 400, {"ok": False, "error": "bad json"})
                return
            code, res = self.pin.verify(req.get("pin") if isinstance(req, dict) else None, lumitron_control.TOKEN)
            await self._send_json(writer, code, res)
            return
        if path == "/api/pair/cancel" and method == "POST":
            self.pin.cancel()
            await self._send_json(writer, 200, {"ok": True})
            return

        if not path.startswith("/api/"):
            await self._send_json(writer, 404, {"ok": False, "error": "not found"})
            return
        if not self._auth_ok(headers):
            await self._send_json(writer, 401, {"ok": False, "error": "unauthorized", "auth_required": True})
            return

        if path == "/api/state" and method == "GET":
            await self._send_json(writer, 200, self._state())
            return
        if path == "/api/scenes" and method == "GET":
            ctl = self.coord.control
            sc = ctl.scene_list() if ctl is not None else []
            await self._send_json(writer, 200, {"ok": True, "scenes": sc})
            return
        if path == "/api/config" and method == "GET":
            doc, h = self.coord.read_config_doc()
            await self._send_json(writer, 200, {"ok": True, "hash": h, "config": doc})
            return
        if path == "/api/config" and method == "PATCH":
            try:
                patch = json.loads(body)
                merged, h = self._patch_config(patch)
            except Exception as e:
                await self._send_json(writer, 400, {"ok": False, "error": str(e)})
                return
            await self._send_json(writer, 200, {"ok": True, "hash": h, "config": merged})
            return
        if path == "/api/config" and method == "PUT":
            try:
                obj = json.loads(body)
                h = self.coord.write_config_doc(obj)
            except Exception as e:
                await self._send_json(writer, 400, {"ok": False, "error": str(e)})
                return
            await self._send_json(writer, 200, {"ok": True, "hash": h})
            return
        if path == "/api/image" and method == "POST":
            try:
                ovr = headers.get("x-lumitron-override") == "1"
                need_persist = self.coord.selection != "screen"
                seq = self.coord.set_http_image(body, override=ovr)
                if need_persist:
                    self._persist_selection("screen")
            except Exception as e:
                await self._send_json(writer, 400, {"ok": False, "error": str(e)})
                return
            await self._send_json(writer, 200, {"ok": True, "scene": "screen", "seq": seq, "bytes": len(body)})
            return
        if path == "/api/cmd" and method == "POST":
            try:
                req = json.loads(body) if body else {}
                code, res = self._handle_cmd(req)
            except Exception as e:
                code, res = 400, {"ok": False, "error": str(e)}
            await self._send_json(writer, code, res)
            return
        await self._send_json(writer, 404, {"ok": False, "error": "not found"})

    async def _client(self, reader, writer):
        mine = False
        try:
            if self._busy >= MAX_CLIENTS:
                await self._send_json(writer, 503, {"ok": False, "error": "busy"})
                return
            self._busy += 1
            mine = True
            method, path, headers, body, err = await self._read_request(reader)
            if err != 200:
                await self._send_json(writer, err, {"ok": False, "error": _STATUS.get(err, "error")})
                return
            await self._route(writer, method, path, headers, body)
        except Exception as e:
            try:
                await self._send_json(writer, 500, {"ok": False, "error": str(e) or "error"})
            except Exception:
                pass
        finally:
            if mine:
                self._busy -= 1
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
