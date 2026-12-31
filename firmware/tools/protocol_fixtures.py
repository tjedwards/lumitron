#!/usr/bin/env python3
"""
tools/protocol_fixtures.py -- golden wire fixtures for protocol/PROTOCOL.md.

Drives the real lumitron_control.Control in the desktop simulator with every fixture
request and compares the replies with protocol/fixtures/*.json:

  python3 tools/protocol_fixtures.py           # check (exit 1 on any mismatch)
  python3 tools/protocol_fixtures.py --write   # regenerate the fixtures from the firmware

The check compares the case list, every request/header/body exactly, and the key set and
value types of every reply (recursively for "selection", "orientation", "update", "boot" and scene catalogue
entries) plus ok/error/v, not volatile values (boot_id, uptime, est_ma, heap ...). A firmware change that adds or removes a reply key fails here
until the fixtures are regenerated, so both sides of the contract change in one commit.
The host checks the same files in host/tests/test_protocol_fixtures.py.
"""

import asyncio
import json
import os
import shutil
import socket
import sys
import tempfile

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)                      # firmware/
REPO_ROOT = os.path.dirname(ROOT)                  # holds firmware/, host/, protocol/
FIXTURES = os.path.join(REPO_ROOT, "protocol", "fixtures")
sys.path.insert(0, TOOLS)

import check_runtime  # noqa: E402  (sets up sys.path and the headless simulator)
import lumitron_control  # noqa: E402
import lumitron_picture  # noqa: E402

ADDR = ("127.0.0.1", 9999)
TOKEN = "fixture-token"
VOLATILE = {"boot_id", "uptime_s", "heap", "est_ma", "budget_ma", "config_hash", "hash", "device_id"}
NESTED = ("selection", "orientation", "update", "boot", "perf")

# (fixture file, case name, request); requests are sent exactly as written.
UDP_CASES = [
    ("hello", {"id": 1, "cmd": "hello"}),
    ("state", {"id": 2, "cmd": "state"}),
    ("state_away", {"id": 26, "cmd": "state", "away": True}),
    ("play_selection", {"id": 3, "cmd": "play", "scene": "matrix"}),
    ("play_lease", {"id": 4, "cmd": "play", "scene": "fire", "for_s": 30}),
    ("play_unknown_scene", {"id": 5, "cmd": "play", "scene": "does_not_exist"}),
    ("release", {"id": 6, "cmd": "release"}),
    ("dim_lease", {"id": 7, "cmd": "dim", "level": 0.3, "fade_ms": 200, "for_s": 60}),
    ("dim_clear", {"id": 8, "cmd": "dim", "level": None}),
    ("overlay_clock_show", {"id": 9, "cmd": "overlay", "name": "clock", "show": True, "for_s": 30}),
    ("preview_orientation", {"id": 10, "cmd": "preview", "invert_x": True, "invert_y": False,
                             "show_orientation": True, "for_s": 5}),
    ("event_sleep", {"id": 11, "cmd": "event", "name": "sleep"}),
    ("event_resume", {"id": 12, "cmd": "event", "name": "resume"}),
    ("event_presence", {"id": 13, "cmd": "event", "name": "presence", "value": "away"}),
    ("reload", {"id": 14, "cmd": "reload"}),
    ("diag", {"id": 27, "cmd": "diag"}),
    ("led_override", {"id": 15, "cmd": "led", "color": [0, 40, 0], "pattern": "blink", "for_s": 5}),
    ("led_clear", {"id": 16, "cmd": "led", "color": None}),
    ("unknown_cmd", {"id": 17, "cmd": "next"}),
    ("picture_dismiss", {"id": 19, "cmd": "picture", "action": "dismiss"}),
    ("picture_replay_none", {"id": 20, "cmd": "picture", "action": "replay"}),
    ("update_dismiss", {"id": 23, "cmd": "update", "action": "dismiss"}),
    ("update_check_disabled", {"id": 24, "cmd": "update", "action": "check"}),
    ("update_settings_bad", {"id": 25, "cmd": "update", "action": "settings", "auto": "always"}),
]


UDP_AFTER_TCP = [
    ("state_with_picture", {"id": 21, "cmd": "state"}),
    ("picture_replay", {"id": 22, "cmd": "picture", "action": "replay"}),
]


def _picture(w, h, frames=1):
    """A show_picture body (protocol/SHARECODE.md section 3, explicit 2-colour palette)."""
    n = (w * h + 1) // 2
    head = bytes([w, h, frames, 0 if frames == 1 else 2, 0 if frames == 1 else 100, 0, 2])
    px = b"".join(bytes((i + k) % 2 * 0x10 for i in range(n)) for k in range(frames))
    return head + bytes([0, 0, 0, 255, 128, 0]) + px



GOOD_CONFIG = {"selection": {"scene": "fire"}, "brightness": {"standard": 0.8, "hdr": 1.0}}
TCP_CASES = [
    ("scenes", {"cmd": "scenes"}, None),
    ("check_config_ok", {"cmd": "check_config"}, GOOD_CONFIG),
    ("check_config_invalid", {"cmd": "check_config"}, {"selection": {"scene": "does_not_exist"}}),
    ("put_config_ok", {"cmd": "put_config"}, GOOD_CONFIG),
    ("get_config_ok", {"cmd": "get_config"}, None),
    ("unknown_cmd", {"cmd": "format_flash"}, None),
    ("show_picture_ok", {"cmd": "show_picture", "fmt": 1}, _picture(21, 31, 2)),
    ("show_picture_wrong_size", {"cmd": "show_picture", "fmt": 1}, _picture(11, 16)),
    ("show_picture_bad_fmt", {"cmd": "show_picture", "fmt": 2}, _picture(21, 31)),
    ("update_dismiss", {"cmd": "update", "action": "dismiss"}, None),
    ("update_check_disabled", {"cmd": "update", "action": "check"}, None),
    ("update_install_disabled", {"cmd": "update", "action": "install"}, None),
    ("update_install_usb_ok_disabled", {"cmd": "update", "action": "install", "usb_ok": True}, None),
    ("update_bad_action", {"cmd": "update", "action": "explode"}, None),
]


def _coord(tmpdir):
    c = check_runtime._coord_1a()
    path = os.path.join(tmpdir, "lumitron.json")
    with open(path, "w") as f:
        json.dump({"selection": {"scene": "fire"}}, f)
    c.config_path = path
    c.config_hash = lumitron_control.file_hash(path)
    return c


def run_udp(ctl, req, token=None):
    sent = []
    ctl._send = lambda obj, addr: sent.append(json.loads(json.dumps(obj)))
    saved = lumitron_control.TOKEN
    lumitron_control.TOKEN = token or ""
    try:
        ctl._handle(json.dumps(req).encode(), ADDR)
    finally:
        lumitron_control.TOKEN = saved
    return sent[-1] if sent else None


def run_tcp(ctl, cases, token=None):
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()

    def call(hdr, body):
        raw = b""
        h = dict(hdr)
        if body is not None:   # bytes: a binary body (show_picture), else JSON
            raw = body if isinstance(body, bytes) else json.dumps(body, separators=(",", ":")).encode()
            h["len"] = len(raw)
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        try:
            s.sendall(json.dumps(h).encode() + b"\n" + raw)
            out = b""
            while not out.endswith(b"\n"):
                ch = s.recv(4096)
                if not ch:
                    break
                out += ch
        finally:
            s.close()
        return json.loads(out)

    async def go():
        ctl.server = await asyncio.start_server(ctl._tcp_client, "127.0.0.1", port)
        loop = asyncio.get_running_loop()
        out = []
        for hdr, body in cases:
            out.append(await loop.run_in_executor(None, call, hdr, body))
        ctl.server.close()
        return out

    saved = lumitron_control.TOKEN
    lumitron_control.TOKEN = token or ""
    try:
        return asyncio.run(go())
    finally:
        lumitron_control.TOKEN = saved


def generate():
    """Run every case against the firmware; returns {file name: fixture document}."""
    real = sys.stdout
    sys.stdout = open(os.devnull, "w")     # the coordinator logs to stdout
    tmpdir = tempfile.mkdtemp(prefix="lumitron_fixtures_")
    try:
        ctl = lumitron_control.Control(_coord(tmpdir), udp_port=0, tcp_port=0)
        ctl.coord.control = ctl
        udp = [{"name": n, "request": r, "reply": run_udp(ctl, r)} for n, r in UDP_CASES]
        bad = {"id": 18, "cmd": "state", "token": "wrong"}
        udp.append({"name": "bad_token", "request": bad, "reply": run_udp(ctl, bad, token=TOKEN)})
        tcp_replies = run_tcp(ctl, [(h, b) for _, h, b in TCP_CASES])
        tcp_replies += run_tcp(ctl, [({"cmd": "scenes", "token": "wrong"}, None)], token=TOKEN)
        # after show_picture_ok: a non-null `picture` state key and a replay that plays
        udp += [{"name": n, "request": r, "reply": run_udp(ctl, r)} for n, r in UDP_AFTER_TCP]
        tcp = []
        for (name, hdr, body), reply in zip(TCP_CASES + [("bad_token", {"cmd": "scenes", "token": "wrong"}, None)],
                                            tcp_replies):
            case = {"name": name, "header": hdr, "reply": reply}
            if isinstance(body, bytes):
                case["body_hex"] = body.hex()
            elif body is not None:
                case["body"] = body
            tcp.append(case)
        pong = ctl.pong.decode()
        ctl.close()
    finally:
        lumitron_picture._pic = lumitron_picture._badge = None
        sys.stdout.close()
        sys.stdout = real
        shutil.rmtree(tmpdir, ignore_errors=True)
    discovery = {
        "port": lumitron_control.UDP_PORT,
        "request": "BPING\n",
        "reply": pong,
        "reply_format": "BPONG C <cols> <rows> <boot_id> <device_id> <proto>\n",
    }
    head = {"proto": lumitron_control.PROTO, "generated_by": "firmware/tools/protocol_fixtures.py --write"}
    return {
        "discovery.json": dict(head, **discovery),
        "udp_5007.json": dict(head, port=lumitron_control.UDP_PORT, cases=udp),
        "tcp_5008.json": dict(head, port=lumitron_control.TCP_PORT, cases=tcp),
    }


def _types(d):
    return {k: type(v).__name__ for k, v in sorted(d.items())}


def _shape(reply):
    """Comparable shape of a reply: keys with value types, nested key sets, non-volatile scalars."""
    if not isinstance(reply, dict):
        return reply
    shape = {"keys": _types(reply)}
    for k in ("ok", "error", "v", "id"):
        if k in reply:
            shape[k] = reply[k]
    for k in NESTED:
        if isinstance(reply.get(k), dict):
            shape[k] = _types(reply[k])
    if isinstance(reply.get("scenes"), list) and reply["scenes"] and isinstance(reply["scenes"][0], dict):
        entry = {}
        for s in reply["scenes"]:
            for kk, vv in s.items():
                entry.setdefault(kk, set()).add(type(vv).__name__)
        shape["scene_entry_keys"] = {kk: sorted(v) for kk, v in sorted(entry.items())}
    return shape


def compare(fresh, golden):
    """List of mismatch messages between freshly generated and committed fixtures."""
    errs = []
    for fname, doc in fresh.items():
        gold = golden.get(fname)
        if gold is None:
            errs.append("%s: missing (run with --write)" % fname)
            continue
        if gold.get("proto") != doc["proto"]:
            errs.append("%s: proto %s != firmware PROTO %s" % (fname, gold.get("proto"), doc["proto"]))
        if fname == "discovery.json":
            if gold["reply"].split()[:2] != doc["reply"].split()[:2] or len(gold["reply"].split()) != len(
                    doc["reply"].split()) or gold["reply"].split()[-1] != doc["reply"].split()[-1]:
                errs.append("discovery: BPONG %r does not match %r" % (doc["reply"], gold["reply"]))
            continue
        gcases = {c["name"]: c for c in gold.get("cases", [])}
        for name in sorted(set(gcases) - {c["name"] for c in doc["cases"]}):
            errs.append("%s/%s: fixture case no longer generated (run with --write)" % (fname, name))
        for case in doc["cases"]:
            g = gcases.get(case["name"])
            if g is None:
                errs.append("%s/%s: missing case" % (fname, case["name"]))
                continue
            for part in ("request", "header", "body", "body_hex"):
                if case.get(part) != g.get(part):
                    errs.append("%s/%s: %s %r != fixture %r" % (fname, case["name"], part,
                                                                  case.get(part), g.get(part)))
            a, b = _shape(case["reply"]), _shape(g["reply"])
            if a != b:
                errs.append("%s/%s: firmware reply %s != fixture %s" % (fname, case["name"], a, b))
    return errs


def load_golden():
    out = {}
    for fname in ("discovery.json", "udp_5007.json", "tcp_5008.json"):
        p = os.path.join(FIXTURES, fname)
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                out[fname] = json.load(f)
    return out


def write(docs):
    os.makedirs(FIXTURES, exist_ok=True)
    for fname, doc in docs.items():
        with open(os.path.join(FIXTURES, fname), "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=2, sort_keys=False)
            f.write("\n")


def _stable(docs):
    """Pin volatile values so regenerated fixtures diff cleanly."""
    for doc in docs.values():
        for case in doc.get("cases", []):
            r = case["reply"]
            for k in VOLATILE & set(r):
                r[k] = {"boot_id": 123456789, "uptime_s": 42, "heap": 1460864, "est_ma": 500,
                        "budget_ma": 2096, "config_hash": "0a1b2c3d", "hash": "0a1b2c3d",
                        "device_id": "a1b2c3d4e5f6"}[k]
        if "reply" in doc and isinstance(doc["reply"], str):
            parts = doc["reply"].split()
            parts[4], parts[5] = "123456789", "a1b2c3d4e5f6"
            doc["reply"] = " ".join(parts) + "\n"
    return docs


def main(argv):
    docs = _stable(generate())
    if "--write" in argv:
        write(docs)
        print("wrote %d fixture files to %s" % (len(docs), FIXTURES))
        return 0
    errs = compare(docs, load_golden())
    for e in errs:
        print("FAIL " + e)
    print("%d protocol fixture mismatch(es)" % len(errs))
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
