#!/usr/bin/env python3
"""
tools/lumitron_ctl.py -- Command-line control of a panel running the coordinator
(UDP 5007 commands, TCP 5008 config push; see lumitron_control.py for the protocol).

  python3 tools/lumitron_ctl.py discover [192.168.1.0]     # unicast BPING sweep of a /24
  python3 tools/lumitron_ctl.py --host 192.0.2.85 state
  python3 tools/lumitron_ctl.py --host ... play fire [--for 60] [--params '{"brightness":0.05}']
  python3 tools/lumitron_ctl.py --host ... release         (end the current play lease)
  python3 tools/lumitron_ctl.py --host ... dim 0.3 [--fade 1500] [--for 600]   (dim auto = clear)
  python3 tools/lumitron_ctl.py --host ... overlay clock --show [--for 30] [--cfg '{"layout":"row"}']
  python3 tools/lumitron_ctl.py --host ... event sleep|resume|shutdown|presence [value]
  python3 tools/lumitron_ctl.py --host ... reload
  python3 tools/lumitron_ctl.py --host ... led 0,0,40 [--pattern blink] [--period 1000] [--for 30]
  python3 tools/lumitron_ctl.py --host ... led off          (clears the override)
  python3 tools/lumitron_ctl.py --host ... push-config lumitron.json
  python3 tools/lumitron_ctl.py --host ... check-config lumitron.json   (validate only, nothing written)
  python3 tools/lumitron_ctl.py --host ... scenes          (scene catalogue: title, kind)
  python3 tools/lumitron_ctl.py --host ... update check|install|dismiss   (OTA, protocol/OTA.md section 11)
  python3 tools/lumitron_ctl.py --host ... update settings [--auto notify] [--channel beta]

--host defaults to $LUMITRON_HOST; --token to $LUMITRON_TOKEN (only needed when the panel's
local_secrets.py sets CONTROL_TOKEN). This is the reference client for the PC daemon (host/, protocol/PROTOCOL.md).
"""

import argparse
import ipaddress
import json
import os
import socket
import sys
import time

UDP_PORT = 5007
TCP_PORT = 5008


def request(host, obj, token=None, timeout=0.6, tries=3):
    """Send one JSON command, wait for the reply with the same id (retries on loss)."""
    rid = int(time.time() * 1000) & 0x7FFFFFFF
    obj = dict(obj, id=rid)
    if token:
        obj["token"] = token
    data = json.dumps(obj).encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        for _ in range(tries):
            s.sendto(data, (host, UDP_PORT))
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    reply, _ = s.recvfrom(2048)
                except socket.timeout:
                    break
                try:
                    r = json.loads(reply)
                except ValueError:
                    continue
                if r.get("id") == rid:
                    return r
        return {"ok": False, "error": "no reply from %s:%d" % (host, UDP_PORT)}
    finally:
        s.close()


def discover(base, timeout=1.5):
    """Unicast BPING to every address of a /24 (broadcast replies get dropped by ufw)."""
    net = ipaddress.ip_network(base + "/24", strict=False)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(0.05)
    found = []
    for ip in net.hosts():
        try:
            s.sendto(b"BPING\n", (str(ip), UDP_PORT))
        except OSError:
            pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            data, addr = s.recvfrom(256)
        except socket.timeout:
            continue
        if data.startswith(b"BPONG C"):
            found.append((addr[0], data.decode().strip()))
    s.close()
    return found


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # no traffic; just picks the outgoing interface
        return s.getsockname()[0]
    finally:
        s.close()


def tcp_request(host, hdr, body=b"", token=None):
    """One TCP 5008 exchange: header line (+ body) -> the panel's one-line JSON reply."""
    hdr = dict(hdr)
    if body:
        hdr["len"] = len(body)
    if token:
        hdr["token"] = token
    with socket.create_connection((host, TCP_PORT), timeout=5) as c:
        try:
            c.sendall(json.dumps(hdr).encode() + b"\n" + body)
        except OSError:
            pass  # the panel may reject early (token / size) and close: still read its reply
        reply = b""
        while not reply.endswith(b"\n"):
            chunk = c.recv(256)
            if not chunk:
                break
            reply += chunk
    return json.loads(reply or b'{"ok": false, "error": "no reply"}')


def push_config(host, path, token=None, cmd="put_config"):
    with open(path, "rb") as f:
        body = f.read()
    json.loads(body)  # refuse to send invalid JSON
    return tcp_request(host, {"cmd": cmd}, body, token)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default=os.environ.get("LUMITRON_HOST"))
    ap.add_argument("--token", default=os.environ.get("LUMITRON_TOKEN"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("discover")
    p.add_argument("subnet", nargs="?")
    sub.add_parser("state")
    p = sub.add_parser("play")
    p.add_argument("scene")
    p.add_argument("--for", dest="for_s", type=float)
    p.add_argument("--params")
    sub.add_parser("release")
    p = sub.add_parser("dim")
    p.add_argument("level", help="0..1, or 'auto' to clear manual dim / lease")
    p.add_argument("--fade", type=int, default=800)
    p.add_argument("--for", dest="for_s", type=float)
    p = sub.add_parser("overlay")
    p.add_argument("name")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--show", action="store_true")
    g.add_argument("--hide", action="store_true")
    p.add_argument("--cfg")
    p.add_argument("--for", dest="for_s", type=float)
    p = sub.add_parser("event")
    p.add_argument("name", choices=["sleep", "shutdown", "resume", "presence"])
    p.add_argument("value", nargs="?")
    sub.add_parser("reload")
    p = sub.add_parser("led")
    p.add_argument("color", help="R,G,B (0..255 each), or 'off' to clear the override")
    p.add_argument("--pattern", choices=["solid", "blink", "breathe", "flash"], default="solid")
    p.add_argument("--period", type=int, help="blink / breathe period or flash length (ms)")
    p.add_argument("--for", dest="for_s", type=float)
    p = sub.add_parser("push-config")
    p.add_argument("file")
    p = sub.add_parser("check-config")
    p.add_argument("file")
    sub.add_parser("scenes")
    p = sub.add_parser("update")
    p.add_argument("action", choices=["check", "install", "dismiss", "settings"])
    p.add_argument("--auto", choices=["auto", "notify", "off"])
    p.add_argument("--channel", choices=["stable", "beta"])
    a = ap.parse_args()

    if a.cmd == "discover":
        found = discover(a.subnet or local_ip())
        for ip, pong in found:
            print(ip, pong)
        if not found:
            print("no panels found")
        return 0 if found else 1

    if not a.host:
        sys.exit("--host (or $LUMITRON_HOST) is required; try `discover` first")

    if a.cmd == "push-config":
        r = push_config(a.host, a.file, a.token)
    elif a.cmd == "check-config":
        r = push_config(a.host, a.file, a.token, cmd="check_config")
    elif a.cmd == "scenes":
        r = tcp_request(a.host, {"cmd": "scenes"}, token=a.token)
    else:
        obj = {"cmd": a.cmd}
        if a.cmd == "play":
            obj["scene"] = a.scene
            if a.for_s is not None:
                obj["for_s"] = a.for_s
            if a.params:
                obj["params"] = json.loads(a.params)
        elif a.cmd == "dim":
            obj.update(level=None if a.level == "auto" else float(a.level), fade_ms=a.fade)
            if a.for_s is not None:
                obj["for_s"] = a.for_s
        elif a.cmd == "overlay":
            obj["name"] = a.name
            if a.show or a.hide:
                obj["show"] = bool(a.show)
            if a.cfg:
                obj["cfg"] = json.loads(a.cfg)
            if a.for_s is not None:
                obj["for_s"] = a.for_s
        elif a.cmd == "update":
            obj["action"] = a.action
            if a.auto:
                obj["auto"] = a.auto
            if a.channel:
                obj["channel"] = a.channel
        elif a.cmd == "event":
            obj["name"] = a.name
            if a.value is not None:
                obj["value"] = a.value
        elif a.cmd == "led":
            if a.color == "off":
                obj["color"] = None
            else:
                obj.update(color=[int(v) for v in a.color.split(",")], pattern=a.pattern)
                if a.period is not None:
                    obj["period_ms"] = a.period
                if a.for_s is not None:
                    obj["for_s"] = a.for_s
        r = request(a.host, obj, a.token)
    print(json.dumps(r, indent=2))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
