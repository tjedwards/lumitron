"""Host side of the golden wire fixtures in protocol/fixtures/ (see protocol/PROTOCOL.md).

The firmware side is firmware/tools/protocol_fixtures.py (run by tools/check_runtime.py).
"""

import asyncio
import json
import unittest
from pathlib import Path

from lumitron_host.lumitron_client import SUPPORTED_PROTOS, LumitronClient, parse_pong
from lumitron_host.lumitron_state import REPORTED_KEYS, describe_boot

FIXTURES = Path(__file__).resolve().parents[2] / "protocol" / "fixtures"


def _load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class _FakeTransport:
    def __init__(self, client, replies):
        self.client, self.replies, self.sent = client, replies, []

    def sendto(self, data, addr):
        req = json.loads(data)
        self.sent.append(req)
        # a request that repeats (state before and after show_picture) gets its replies in order
        reply = dict(self.replies[req["cmd"], json.dumps({k: v for k, v in req.items() if k != "id"},
                                                        sort_keys=True)].pop(0))
        reply["id"] = req["id"]
        asyncio.get_running_loop().call_soon(self.client._on_datagram, json.dumps(reply).encode(), addr)

    def close(self):
        pass


class ProtocolFixtureTests(unittest.TestCase):
    def test_fixture_proto_is_supported(self):
        for name in ("discovery.json", "udp_5007.json", "tcp_5008.json"):
            self.assertIn(_load(name)["proto"], SUPPORTED_PROTOS, name)

    def test_bpong_parses(self):
        d = _load("discovery.json")
        pong = parse_pong(d["reply"].encode("ascii"))
        self.assertIsNotNone(pong)
        self.assertEqual(pong.proto, d["proto"])
        self.assertEqual((pong.cols, pong.rows), (21, 31))
        self.assertEqual(d["request"], "BPING\n")

    def test_every_reply_carries_a_supported_v(self):
        for name in ("udp_5007.json", "tcp_5008.json"):
            for case in _load(name)["cases"]:
                self.assertIn(case["reply"].get("v"), SUPPORTED_PROTOS, f"{name}/{case['name']}")
                self.assertIn("ok", case["reply"], f"{name}/{case['name']}")
                if not case["reply"]["ok"]:
                    self.assertIsInstance(case["reply"].get("error"), str, f"{name}/{case['name']}")

    def test_udp_replies_echo_the_request_id(self):
        for case in _load("udp_5007.json")["cases"]:
            self.assertEqual(case["reply"]["id"], case["request"]["id"], case["name"])

    def test_state_has_every_key_the_host_reads(self):
        cases = {c["name"]: c for c in _load("udp_5007.json")["cases"]}
        for name in ("state", "hello"):
            # `playing` is sent only while the "random" selection plays (PROTOCOL.md 4.1)
            missing = set(REPORTED_KEYS) - set(cases[name]["reply"]) - {"playing"}
            self.assertFalse(missing, f"{name} reply lacks {sorted(missing)}")

    def test_replies_have_the_other_keys_the_host_reads(self):
        # Read outside REPORTED_KEYS: cli `lumitron status` (est_ma, budget_ma, uptime_s,
        # presence), lumitron.py (device_id from hello), push_config (hash), the catalogue (scenes).
        udp = {c["name"]: c["reply"] for c in _load("udp_5007.json")["cases"]}
        tcp = {c["name"]: c["reply"] for c in _load("tcp_5008.json")["cases"]}
        for key in ("est_ma", "budget_ma", "uptime_s", "presence"):
            self.assertIn(key, udp["state"], key)
        # the catalogue refresh key (lumitron.py); the legacy `scenes` list may be left out (PROTOCOL.md 4.1)
        for name in ("state", "hello"):
            self.assertRegex(udp[name].get("scenes_hash") or "", r"^[0-9a-f]{8}$", name)
        self.assertIn("device_id", udp["hello"])
        self.assertIsInstance(tcp["put_config_ok"].get("hash"), str)
        self.assertIsInstance(tcp["scenes"].get("scenes"), list)
        self.assertIsInstance(tcp["check_config_invalid"].get("error"), str)
        # lumitron.py keeps these `diag` keys and describe_boot reads the boot.* ones
        for key in ("boot", "temp_c", "max_c", "up_s", "driver", "perf"):
            self.assertIn(key, udp["diag"], key)
        for key in ("cause", "why", "prev_up_s", "prev_temp_c", "prev_max_c", "prev_scene"):
            self.assertIn(key, udp["diag"]["boot"], key)
        self.assertIsInstance(describe_boot(udp["diag"]), str)

    def test_host_compiles_the_config_body_the_firmware_accepted(self):
        from lumitron_host.lumitron_config import panel_body

        tcp = {c["name"]: c for c in _load("tcp_5008.json")["cases"]}
        accepted = tcp["check_config_ok"]["body"]
        self.assertTrue(tcp["check_config_ok"]["reply"]["ok"])
        host_doc = dict(accepted, pc={"host": "auto"}, version=1)  # host-only keys are stripped
        self.assertEqual(json.loads(panel_body(host_doc)), accepted)

    def test_scene_catalogue_entries(self):
        cases = {c["name"]: c for c in _load("tcp_5008.json")["cases"]}
        scenes = cases["scenes"]["reply"]["scenes"]
        self.assertTrue(scenes)
        for s in scenes:
            self.assertTrue({"name", "title", "kind", "max_brightness", "hdr", "needs_pc"} <= set(s), s)
            self.assertIn(s["kind"], ("ambient", "clock", "live"))

    def test_client_udp_requests_match_fixtures(self):
        cases = [c for c in _load("udp_5007.json")["cases"] if "token" not in c["request"]]

        async def go():
            client = LumitronClient()
            replies = {}
            for c in cases:
                args = {k: v for k, v in c["request"].items() if k not in ("id", "cmd")}
                key = json.dumps({"cmd": c["request"]["cmd"], **args}, sort_keys=True)
                replies.setdefault((c["request"]["cmd"], key), []).append(c["reply"])
            client._transport = _FakeTransport(client, replies)
            got = []
            for c in cases:
                args = {k: v for k, v in c["request"].items() if k not in ("id", "cmd")}
                got.append(await client.request("192.0.2.85", c["request"]["cmd"], timeout=1.0, **args))
            return client._transport.sent, got

        sent, got = asyncio.run(go())
        for c, req, reply in zip(cases, sent, got):
            self.assertEqual({k: v for k, v in req.items() if k != "id"},
                             {k: v for k, v in c["request"].items() if k != "id"}, c["name"])
            self.assertEqual({k: v for k, v in reply.items() if k != "id"},
                             {k: v for k, v in c["reply"].items() if k != "id"}, c["name"])

    def test_client_tcp_exchanges_match_fixtures(self):
        cases = [c for c in _load("tcp_5008.json")["cases"] if "token" not in c["header"]]

        async def go():
            seen = []

            async def handle(reader, writer):
                hdr = json.loads(await reader.readline())
                body = await reader.readexactly(hdr["len"]) if "len" in hdr else b""
                seen.append((hdr, body))
                case = cases[len(seen) - 1]
                writer.write(json.dumps(case["reply"]).encode() + b"\n")
                await writer.drain()
                writer.close()

            server = await asyncio.start_server(handle, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            client = LumitronClient(tcp_port=port)
            replies = []
            for c in cases:
                if "body_hex" in c:      # binary body (show_picture)
                    body = bytes.fromhex(c["body_hex"])
                else:
                    body = json.dumps(c["body"]).encode() if "body" in c else None
                extra = {k: v for k, v in c["header"].items() if k != "cmd"}
                replies.append(await client.tcp_command("127.0.0.1", c["header"]["cmd"], body, extra=extra))
            server.close()
            await server.wait_closed()
            return seen, replies

        seen, replies = asyncio.run(go())
        for c, (hdr, body), reply in zip(cases, seen, replies):
            expect = dict(c["header"])
            if "body" in c:
                expect["len"] = len(body)
                self.assertEqual(json.loads(body), c["body"], c["name"])
            if "body_hex" in c:
                expect["len"] = len(body)
                self.assertEqual(body.hex(), c["body_hex"], c["name"])
            self.assertEqual(hdr, expect, c["name"])
            self.assertEqual(reply, c["reply"], c["name"])

    def test_show_picture_bodies_are_sharecode_bodies(self):
        """The firmware's show_picture fixtures are format-1 bodies the host codec accepts."""
        from lumitron_host import sharecode

        for c in _load("tcp_5008.json")["cases"]:
            if c["header"].get("cmd") == "show_picture":
                with self.subTest(c["name"]):
                    pic = sharecode.parse_body(bytes.fromhex(c["body_hex"]), explicit_only=True)
                    self.assertEqual(sharecode.wire_body(pic).hex(), c["body_hex"])
                    self.assertIn(c["header"]["fmt"], (sharecode.VERSION, 2))   # 2: the "unknown fmt" case


if __name__ == "__main__":
    unittest.main()
