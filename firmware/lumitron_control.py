"""
lumitron_control.py -- PC control link for the coordinator (Lumitron Phase 3; PROTO = 1 additive).

UDP 5007 -- discovery, state, commands, events (JSON datagrams < 1.4 KB)
  Discovery:  PC -> panel  b"BPING\\n"
              panel -> PC  b"BPONG C <cols> <rows> <boot_id> <device_id> <proto>\\n"
              (unicast: the PC daemon already sweeps its /24 because broadcast
              replies are dropped by ufw; PROTO stays 1 for compatibility)
  Request:    {"id": 7, "cmd": "<name>", ...args, "token": "..."}   (token only if
              device.json has "control_token"; legacy: local_secrets.CONTROL_TOKEN)
  Reply:      {"id": 7, "v": 1, "ok": true, ...}  or  {"id": 7, "v": 1, "ok": false, "error": "..."}
  The full contract (and the proto skew rule) is protocol/PROTOCOL.md in the repo.

  cmd           args                                       effect
  hello/state   away? (bool, optional on state)            returns the panel state; `away` records
                                                           whether the host user is locked/idle
                                                           (for OTA auto-install; stale after 5 min)
  play          scene, for_s?, params?                     play a scene next (fade); without for_s
                                                           updates the in-RAM selection and plays
                                                           forever; with for_s it is a lease, after
                                                           which the selection resumes. Repeating
                                                           a leased scene extends the lease.
  release       -                                          end any active/pending play lease now
                                                           and return to the selection
  dim           level 0..1 | null, fade_ms?, for_s?        master dim (replace mode only): with
                                                           for_s a lease, else manual dim; level
                                                           null clears both (back to base dim)
  overlay       name, show?, cfg?, for_s?                  show/hide/configure an overlay; with
                                                           for_s a lease on top of the config: on
                                                           expiry the overlay is what the config
                                                           says again (absent if it has none).
                                                           show false when the clock does not
                                                           exist is ok
  preview       invert_x?, invert_y?,                      orientation preview lease (default 30 s):
                show_orientation?, for_s?                  applies invert flags + orientation overlay
                                                           (ov_orient.py, restarting the scene if
                                                           orientation changed); reverts to the
                                                           config's orientation on expiry or when
                                                           show_orientation is false
  event         name: sleep|shutdown|resume|presence,      sleep/shutdown -> USB power budget
                value?                                     now (before the rail switches);
                                                           resume -> main; presence recorded
  reload        -                                          re-read lumitron.json at the
                                                           next scene boundary
  update        action: check|install|dismiss|settings,    OTA "Check now" (protocol/OTA.md section 11):
                auto?, channel? (settings),                check = fetch + verify + report, install =
                usb_ok? (install)                          also install a newer version (usb_ok: even
                                                           on the USB rail, user confirmed), dismiss =
                                                           clear the rolled-back event, settings =
                                                           save auto_update/channel in device.json
  led           color [r,g,b] 0..255 | null,               debug override of the board's status LED
                pattern?: solid|blink|breathe|flash,       (lumitron_led.py) for for_s seconds
                period_ms? 50..60000, for_s?               (default 10); flash is one-shot
                                                           (period_ms long, default 300);
                                                           color null clears. Scaled by
                                                           status_led.level (or status_led_level).

  State replies include:
    "scene"        currently running scene name (or null)
    "scene_seq"    int, incremented when a newly switched-to scene presents its first frame
    "pending"      scene name currently being switched to (queued/fading/loading), or null
    "scene_error"  {"scene", "error"} for the last failed switch/crash (cleared on the next
                   successful switch), or null
    "selection"    {"scene": "<name>"}
    "orientation"  {"invert_x": bool, "invert_y": bool}
    "led"          active status LED base/mode ("error" | "ok_pc" | "ok" | "override" |
                   "flash"; null when the device has no status LED)
    "manual_dim"   float | null
    "config_hash"  8-hex FNV hash of the loaded config file (incl. legacy buddy_config.json)
    "scenes_hash"  8-hex FNV hash of the scene names; the names themselves come from TCP
                   `scenes` (the legacy "scenes" list is left out once the reply would
                   not fit one datagram)
  Accepted action commands (other than hello/state/led) trigger a one-shot single white
  status LED flash. `led` with color null clears both an override and a running flash.

TCP 5008 -- config push and catalogue (the PC config JSON is the source of truth)
  One client at a time (a second one gets {"ok": false, "error": "busy"}). The PC sends
  one JSON header line (+ "token" if CONTROL_TOKEN is set), the panel replies with one
  JSON line (always with "v": PROTO) and closes:
  {"cmd": "put_config", "len": N}\\n + N bytes of JSON: streamed to lumitron.json.tmp,
      validated, renamed over lumitron.json; reply {"ok": true, "hash": "<8 hex>"}
      and applied live (brightness, dim, overlays, status_led update without restarting
      the running scene; selection or orientation changes trigger a switch/restart).
      The loaded file's hash is in every state reply ("config_hash").
  {"cmd": "check_config", "len": N}\\n + N bytes: the same size limit and validation as
      put_config, but in RAM only (never written, nothing reloaded); reply {"ok": true}
      or {"ok": false, "error": "..."}.
  {"cmd": "scenes"}\\n: reply {"ok": true, "scenes": [{"name", "title", "kind",
      "max_brightness", "hdr", "needs_pc"}, ...]} (scenes.py; kind = ambient | clock | live;
      hidden "notify" scenes such as `picture` are left out).
  {"cmd": "show_picture", "fmt": 1, "len": N}\\n + N bytes: a share-code picture already
      decoded and fitted by the PC (lumitron_picture.py); plays N loops, then a badge until
      UDP `picture` {"action": "dismiss"}. Reply {"ok": true, "play_s": <lease s>}.
  {"cmd": "update", "action": "check"|"install"|"dismiss"|"settings", ...}\\n: OTA command
      mirroring UDP `update` (protocol/OTA.md section 11). Reply {"ok": true, "update": {...}}.
  Anything else: {"ok": false, "error": "unknown cmd"}.

Leases are tracked with monotonic ticks, so if the PC daemon dies every override
simply expires and the panel goes back to its selection.
"""

import gc
import json
import os
import random
import socket

import lumitron_picture
import scenes
from lumitron_run import IS_MICROPYTHON, asyncio, frame_hash, sleep_ms, ticks_diff, ticks_ms, wait_readable

PROTO = 1
UDP_PORT = 5007
TCP_PORT = 5008
MAX_CONFIG_BYTES = 16384
MAX_HEADER_BYTES = 256
TCP_TIMEOUT_S = 5            # every TCP read / write; a stalled client is dropped
MAX_DATAGRAMS_PER_TICK = 8   # bounded UDP drain so a flood cannot starve rendering
MAX_LEASE_S = 5 * 86400      # ticks_diff is safe up to ~6.2 days
POLL_MS = 25
UDP_REPLY_MAX = 1400         # bytes: a bigger datagram fragments (PROTOCOL.md section 2)

import devices

TOKEN = devices.local_settings()["token"]


def _lease(req):
    """for_s as a positive number of seconds (capped), or None for 'no lease'."""
    v = req.get("for_s")
    if v is None:
        return None
    v = float(v)
    if v <= 0:
        raise ValueError("for_s must be > 0")
    return MAX_LEASE_S if v > MAX_LEASE_S else v


def file_hash(path):
    try:
        with open(path, "rb") as f:
            return "%08x" % frame_hash(f.read())
    except OSError:
        return None


def encode_reply(obj):
    """One UDP 5007 reply as bytes. A state reply that would not fit one datagram drops the legacy `scenes`
    name list (PROTOCOL.md 4.1): hosts read the names from the TCP catalogue, refreshed on `scenes_hash`."""
    data = json.dumps(obj).encode()
    if len(data) > UDP_REPLY_MAX and "scenes" in obj:
        obj.pop("scenes")
        data = json.dumps(obj).encode()
    return data


class Control:
    def __init__(self, coord, udp_port=UDP_PORT, tcp_port=TCP_PORT):
        self.coord = coord
        self.udp_port = udp_port
        self.tcp_port = tcp_port
        self.boot_id = random.getrandbits(30)
        self.sock = None
        self._udp_task = None
        self.server = None
        self.presence = None
        self.away = None
        self.away_ms = None
        self.last_pc_ms = None
        self.requests = 0
        self.bad = 0
        self._pushing = False
        self.uptime_s = 0
        self._up_t = ticks_ms()
        self._hashed_names = None
        self._names_hash = None
        self._scenes_overflow_hash = None
        self.refresh_pong()

    def refresh_pong(self):
        cfg = self.coord.cfg
        self.pong = ("BPONG C %d %d %d %s %d\n" % (cfg["cols"], cfg["rows"], self.boot_id,
                                                  cfg.get("device_id") or "desktop", PROTO)).encode()

    # --- lifecycle -----------------------------------------------------------------
    async def start(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            except Exception:
                pass
            s.bind(("0.0.0.0", self.udp_port))
            s.setblocking(False)
            self.sock = s
            self._udp_task = asyncio.create_task(self._udp_loop())
        except Exception as e:
            print("[control] UDP :%d unavailable: %s" % (self.udp_port, e))
        try:
            self.server = await asyncio.start_server(self._tcp_client, "0.0.0.0", self.tcp_port)
        except Exception as e:
            print("[control] TCP :%d unavailable: %s" % (self.tcp_port, e))
        print("[control] listening on UDP :%d / TCP :%d (boot %d%s)"
              % (self.udp_port, self.tcp_port, self.boot_id, ", token" if TOKEN else ""))

    def close(self):
        if self._udp_task is not None:
            self._udp_task.cancel()
            self._udp_task = None
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
        if self.server is not None:
            try:
                self.server.close()
            except Exception:
                pass
            self.server = None

    # --- UDP ---------------------------------------------------------------------------
    async def _udp_loop(self):
        while self.sock is not None:
            # uptime without ticks wraparound (ticks_diff is only safe for ~6 days)
            now = ticks_ms()
            d = ticks_diff(now, self._up_t)
            if d >= 1000:
                self.uptime_s += d // 1000
                self._up_t = now - (d % 1000)
            n = 0
            while n < MAX_DATAGRAMS_PER_TICK:
                try:
                    data, addr = self.sock.recvfrom(1500)
                except OSError:
                    break
                except AttributeError:
                    return  # closed
                n += 1
                self._handle(data, addr)
            if self.sock is None:
                return
            if n >= MAX_DATAGRAMS_PER_TICK:
                await sleep_ms(0)
            else:
                await wait_readable(self.sock, 1000)

    def _send(self, obj, addr):
        had_scenes = "scenes" in obj
        data = encode_reply(obj)
        if had_scenes and "scenes" not in obj:
            self._scenes_overflow_hash = obj.get("scenes_hash")
        try:
            self.sock.sendto(data, addr)
        except Exception:
            pass

    def _handle(self, data, addr):
        if data.startswith(b"BPING"):
            try:
                self.sock.sendto(self.pong, addr)
            except Exception:
                pass
            return
        try:
            req = json.loads(data)
            if not isinstance(req, dict):
                raise ValueError("not an object")
        except Exception:
            self.bad += 1
            return
        rid = req.get("id")
        if TOKEN and req.get("token") != TOKEN:
            self._send({"id": rid, "v": PROTO, "ok": False, "error": "bad token"}, addr)
            return
        self.requests += 1
        self.last_pc_ms = ticks_ms()
        cmd = str(req.get("cmd"))
        fn = getattr(self, "cmd_" + cmd, None)
        if fn is None:
            self._send({"id": rid, "v": PROTO, "ok": False, "error": "unknown cmd"}, addr)
            return
        try:
            res = fn(req) or {}
            res["ok"] = True
            if cmd not in ("hello", "state", "led", "diag"):  # read-only: no "accepted a change" flash
                self.coord.led.flash("cmd")
        except Exception as e:
            res = {"ok": False, "error": str(e)}
        res["id"] = rid
        res["v"] = PROTO
        self._send(res, addr)

    # --- commands --------------------------------------------------------------------
    def state(self):
        c = self.coord
        out = c.out
        scene, pending = c.current, c.pending_scene()
        if c.random_round and c.selection == scenes.RANDOM_SCENE:
            # the PC confirms a switch by `scene` == its selection: report the selection, and the real one in `playing`
            scene = scenes.RANDOM_SCENE
            if pending is not None and not (c.pending is not None and c.pending.get("leased")):
                pending = None
        names = c.scene_names()
        sh = self.scenes_hash(names)
        st = {
            "scene": scene,
            "scene_seq": c.scene_seq,
            "pending": pending,
            "scene_error": c.scene_error,
            "selection": {"scene": c.selection},
            "scenes_hash": sh,
            "rail": out.power.rail,
            "budget_ma": int(out.power.led_budget_ma()),
            "est_ma": int(out.est_ma),
            "dim": round(out.dim, 3),
            "overlays": c.overlay_states(),
            "clock": c.clock_state(),
            "orientation": {"invert_x": c._orient[0], "invert_y": c._orient[1], "landscape": c._orient[2]},
            "cols": c.cfg["cols"],
            "rows": c.cfg["rows"],
            "time_valid": c.time_valid(),
            "config_hash": c.config_hash,
            "boot_id": self.boot_id,
            "device_id": c.cfg.get("device_id"),
            "uptime_s": self.uptime_s,
            "presence": self.presence,
            "led": c.led.name(),
            "manual_dim": _r3(c.manual_dim),
            "picture": lumitron_picture.state(),
        }
        if sh != self._scenes_overflow_hash:
            st["scenes"] = names  # legacy: dropped when the reply would not fit (encode_reply)
        if scene != c.current:
            st["playing"] = c.current  # "random": the scene it is playing now (absent otherwise: UDP reply size)
        ota = c.ota
        st["version"] = ota.version if ota is not None else "dev"
        st["channel"] = ota.settings["channel"] if ota is not None else "stable"
        st["update"] = ota.status() if ota is not None else None
        if IS_MICROPYTHON:
            import gc
            st["heap"] = gc.mem_free()
        return st

    def scenes_hash(self, names):
        """8-hex FNV-1a of the selectable scene names; cached: the registry rarely changes."""
        if names != self._hashed_names:
            self._hashed_names = names
            self._names_hash = "%08x" % frame_hash("\n".join(names).encode())
        return self._names_hash

    def set_away(self, away):
        if isinstance(away, bool):
            self.away = away
            self.away_ms = ticks_ms()

    def cmd_hello(self, req):
        self.set_away(req.get("away"))
        return self.state()

    def cmd_state(self, req):
        self.set_away(req.get("away"))
        return self.state()

    def cmd_play(self, req):
        params = req.get("params")
        if params is not None and not isinstance(params, dict):
            raise ValueError("params must be an object")
        import scenes
        if (scenes.SCENES.get(req.get("scene")) or {}).get("kind") == "notify":
            raise ValueError("unknown scene")      # hidden scenes start only by their own command
        for_s = _lease(req)
        if for_s is not None and self.coord.phone_override:
            return {"scene": req.get("scene")}
        if for_s is None:
            self.coord.clear_phone_override()
        err = self.coord.request_scene(req.get("scene"), for_s, params)
        if err:
            raise ValueError(err)
        return {"scene": req.get("scene")}

    def cmd_release(self, req):
        released = self.coord.request_release()
        return {"released": released, "selection": {"scene": self.coord.selection}}

    def cmd_dim(self, req):
        """Replace-mode master dim: level 0..1 (manual, or a lease with for_s); level null clears."""
        fade = int(req.get("fade_ms", 800))
        level = req.get("level", 1.0)
        if level is not None:
            level = float(level)
            level = 0.0 if level < 0.0 else (1.0 if level > 1.0 else level)
        for_s = _lease(req)
        if for_s is not None and self.coord.phone_override:
            return {"dim": level}
        err = self.coord.set_dim(level, 0 if fade < 0 else fade, for_s, req.get("mode"))
        if err:
            raise ValueError(err)
        return {"dim": level}

    def cmd_overlay(self, req):
        name = req.get("name")
        cfg = req.get("cfg")
        if cfg is not None:
            if not isinstance(cfg, dict):
                raise ValueError("cfg must be an object")
            if name == "clock":
                import ov_clock
                err = ov_clock.validate_settings(cfg)
                if err:
                    raise ValueError(err)
            elif name == "marquee":
                import ov_marquee
                err = ov_marquee.validate_settings(cfg)
                if err:
                    raise ValueError(err)
        for_s = _lease(req)
        if for_s is not None and self.coord.phone_override:
            return None
        if not self.coord.set_overlay(name, req.get("show"), cfg, for_s):
            raise ValueError("overlay not available")

    def cmd_preview(self, req):
        """Orientation preview lease: invert_x?, invert_y?, landscape?, show_orientation?, for_s?."""
        inv_x = req.get("invert_x")
        inv_y = req.get("invert_y")
        land = req.get("landscape")
        show = req.get("show_orientation", True)
        for k, v in (("invert_x", inv_x), ("invert_y", inv_y), ("landscape", land)):
            if v is not None and not isinstance(v, bool):
                raise ValueError("%s must be a boolean" % k)
        if not isinstance(show, bool):
            raise ValueError("show_orientation must be a boolean")
        return self.coord.set_preview(inv_x, inv_y, show, _lease(req), landscape=land)

    def cmd_event(self, req):
        name = req.get("name")
        power = self.coord.power
        if name in ("sleep", "shutdown"):
            power.set_rail("usb", "pc")
        elif name == "resume":
            power.set_rail("main", "pc")
            self.coord.clear_phone_override()
        elif name == "presence":
            v = req.get("value")
            new_p = v[:32] if isinstance(v, str) else None
            self.presence = new_p
            if self.coord.phone_override and new_p != self.coord._override_presence:
                self.coord.clear_phone_override()
        else:
            raise ValueError("unknown event")
        return {"rail": power.rail}

    def cmd_diag(self, req):
        """Why this boot happened and the chip temperature (lumitron_diag). Its own command, not in `state`:
        the state reply has no room left under the UDP limit."""
        c = self.coord
        d = getattr(c, "diag", None)
        if d is None:
            r = {"boot": None, "temp_c": None, "max_c": None, "up_s": self.uptime_s}
        else:
            r = {"boot": d.boot, "temp_c": d.temp_c, "max_c": d.max_c, "up_s": d.up_s}
        # Memory, for spotting a leak before the low-heap reset: GC heap free, executable heap's largest
        # free block (viper code; coordinator resets below LOW_EXEC_KB), and internal IDF data SRAM
        # (Wi-Fi/lwIP/DMA). Bytes; null in the simulator.
        from lumitron_coord import exec_heap_largest  # here: lumitron_coord imports this module
        r["heap"] = gc.mem_free() if IS_MICROPYTHON else None
        r["exec_largest"] = exec_heap_largest()
        dram_free = dram_largest = None
        if IS_MICROPYTHON:
            try:
                import esp32
                regs = esp32.idf_heap_info(esp32.HEAP_DATA)
                if regs:
                    # Exclude external PSRAM (>= 1 MB) which gc.mem_free() already accounts for.
                    internal = [x for x in regs if x[0] < 1048576] or regs
                    dram_free = sum(x[1] for x in internal)
                    dram_largest = max(x[2] for x in internal)
            except Exception:
                pass
        r["dram_free"] = dram_free
        r["dram_largest"] = dram_largest
        r["driver"] = getattr(c.np, "driver", "rmt" if IS_MICROPYTHON else "mock")
        r["perf"] = c.current_ctx.perf_snapshot() if c.current_ctx is not None else None
        return r

    def cmd_reload(self, req):
        self.coord.request_reload()

    def cmd_picture(self, req):
        """The last share-code picture: action "dismiss" (badge off, stop playing) or "replay"."""
        action = req.get("action")
        if action == "dismiss":
            lumitron_picture.dismiss(self.coord)
            return {"picture": lumitron_picture.state()}
        if action == "replay":
            play_s = lumitron_picture.replay(self.coord)
            return {"picture": lumitron_picture.state(), "play_s": _r3(play_s)}
        raise ValueError("action must be dismiss or replay")

    def cmd_update(self, req):
        """OTA (protocol/OTA.md section 11): UDP/TCP action check / install (manual "Check now") / dismiss / settings."""
        if self.coord.ota is None:
            raise ValueError("updates unavailable")
        return {"update": self.coord.ota.request(req.get("action"), req)}

    def cmd_led(self, req):
        """Status LED override: color [r,g,b] (null clears), pattern, period_ms, for_s."""
        import lumitron_led
        col = req.get("color")
        if col is None:
            self.coord.set_led(None)
            return {"led": None}
        if (not isinstance(col, list) or len(col) != 3
                or not all(isinstance(v, int) and not isinstance(v, bool) for v in col)):
            raise ValueError("color must be [r, g, b] integers")
        rgb = tuple(0 if v < 0 else (255 if v > 255 else v) for v in col)
        pattern = lumitron_led.make_pattern(req.get("pattern", "solid"), req.get("period_ms"))
        self.coord.set_led(rgb, pattern, _lease(req))
        return {"led": list(rgb)}

    # --- TCP config push -----------------------------------------------------------------
    async def _read_header(self, reader):
        """One header line (bounded); returns (header_bytes, bytes already read past it)."""
        buf = b""
        while b"\n" not in buf:
            if len(buf) > MAX_HEADER_BYTES:
                raise ValueError("header too long")
            chunk = await asyncio.wait_for(reader.read(64), TCP_TIMEOUT_S)
            if not chunk:
                raise ValueError("no header")
            buf += chunk
        i = buf.index(b"\n")
        return buf[:i], buf[i + 1:]

    async def _read_body(self, reader, extra, n, write):
        """Feed exactly n body bytes (starting with `extra`, already read) to write()."""
        got = 0
        if extra:
            extra = extra[:n]
            write(extra)
            got = len(extra)
        while got < n:
            chunk = await asyncio.wait_for(reader.read(min(512, n - got)), TCP_TIMEOUT_S)
            if not chunk:
                raise ValueError("short body")
            write(chunk)
            got += len(chunk)

    def scene_list(self):
        import scenes
        out = []
        for name in scenes.SCENES:
            reg = scenes.SCENES[name]
            if reg.get("kind") == "notify":
                continue
            item = {
                "name": name,
                "title": reg.get("title", name),
                "kind": reg.get("kind", "ambient"),
                "max_brightness": reg.get("max_brightness", 0.30),
                "hdr": bool(reg.get("hdr", False)),
                "needs_pc": bool(reg.get("needs_pc", False)),
            }
            if reg.get("options"):
                item["options"] = reg["options"]
            if reg.get("orientations"):
                item["orientations"] = list(reg["orientations"])
            out.append(item)
        return out

    async def _put_config(self, reader, extra, n):
        path = self.coord.config_path
        tmp = path + ".tmp"
        parts = []
        await self._read_body(reader, extra, n, parts.append)
        raw = b"".join(parts)
        parts = None
        obj = json.loads(raw)
        err = self.coord.validate_config(obj)  # validate in RAM before touching flash
        if err:
            raise ValueError("invalid config: %s" % err)
        dr = getattr(self.coord.out.np, "drain", None)
        if dr is not None:
            await dr()
        try:
            with open(tmp, "wb") as f:
                f.write(raw)
            try:
                os.rename(tmp, path)  # atomic replace on LittleFS / POSIX
            except OSError:
                try:
                    os.remove(path)
                except OSError:
                    pass
                os.rename(tmp, path)
        except BaseException:      # incl. a cancelled task (CPython): never leave the .tmp
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        self.coord.clear_phone_override()
        self.coord.apply_pushed_config(obj, path)
        print("[control] new config received (%d bytes)" % n)
        return {"ok": True, "hash": self.coord.config_hash}

    async def _show_picture(self, reader, extra, n):
        gc.collect()                  # a replaced 16 KB picture may still be live
        buf = bytearray(n)            # one allocation, filled in place
        pos = [0]

        def put(chunk):
            k = len(chunk)
            buf[pos[0]:pos[0] + k] = chunk
            pos[0] += k

        await self._read_body(reader, extra, n, put)
        cfg = self.coord.cfg
        pic = lumitron_picture.parse(buf, cfg["cols"], cfg["rows"])
        play_s = lumitron_picture.show(self.coord, pic)
        print("[control] picture %dx%d, %d frame(s), %d bytes" % (pic["w"], pic["h"], pic["frames"], n))
        return {"ok": True, "play_s": _r3(play_s)}

    async def _check_config(self, reader, extra, n):
        parts = []
        await self._read_body(reader, extra, n, parts.append)
        body = b"".join(parts)
        parts = None
        obj = json.loads(body)     # bytes straight in: no third copy as str
        body = None
        err = self.coord.validate_config(obj)
        if err:
            return {"ok": False, "error": "invalid config: %s" % err}
        return {"ok": True}

    async def _tcp_client(self, reader, writer):
        reply = {"ok": False, "error": "bad request"}
        mine = False
        try:
            if self._pushing:
                raise ValueError("busy")
            self._pushing = mine = True
            line, extra = await self._read_header(reader)
            hdr = json.loads(line)
            if not isinstance(hdr, dict):
                raise ValueError("bad header")
            cmd = hdr.get("cmd")
            if TOKEN and hdr.get("token") != TOKEN:
                reply = {"ok": False, "error": "bad token"}
            elif cmd == "scenes":
                reply = {"ok": True, "scenes": self.scene_list()}
            elif cmd == "get_config":
                cfg_doc, h = self.coord.read_config_doc()
                reply = {"ok": True, "hash": h, "config": cfg_doc}
            elif cmd in ("put_config", "check_config"):
                n = hdr.get("len")
                if not isinstance(n, int) or isinstance(n, bool) or n <= 0 or n > MAX_CONFIG_BYTES:
                    raise ValueError("bad length")
                if cmd == "put_config":
                    reply = await self._put_config(reader, extra, n)
                else:
                    reply = await self._check_config(reader, extra, n)
            elif cmd == "show_picture":
                fmt = hdr.get("fmt")
                if not isinstance(fmt, int) or isinstance(fmt, bool) or fmt != lumitron_picture.FMT:
                    raise ValueError("unknown fmt")
                n = hdr.get("len")
                if (not isinstance(n, int) or isinstance(n, bool) or n <= 0
                        or n > lumitron_picture.MAX_BODY):
                    raise ValueError("bad length")
                reply = await self._show_picture(reader, extra, n)
            elif cmd == "update":
                res = self.cmd_update(hdr)
                reply = {"ok": True, "update": res["update"]}
            else:
                reply = {"ok": False, "error": "unknown cmd"}
        except Exception as e:
            reply = {"ok": False, "error": str(e) or e.__class__.__name__}
        finally:
            if mine:
                self._pushing = False
        reply["v"] = PROTO
        try:
            writer.write((json.dumps(reply) + "\n").encode())
            await asyncio.wait_for(writer.drain(), TCP_TIMEOUT_S)
        except Exception:
            pass
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


def _r3(v):
    return None if v is None else round(v, 3)
