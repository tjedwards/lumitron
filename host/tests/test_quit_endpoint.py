"""POST /quit on the daemon's local port: the tray's Quit for scripts (packaging/windows/restart-dev.ps1)."""

from __future__ import annotations

import asyncio
import unittest

from lumitron_host.daemon import LGC6Daemon


class QuitEndpoint(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.d = LGC6Daemon.__new__(LGC6Daemon)
        self.d._stop_event = asyncio.Event()
        self.server = await asyncio.start_server(self.d._handle_http_client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self) -> None:
        self.server.close()
        await self.server.wait_closed()

    async def http(self, method: str, headers: str = "") -> int:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write(f"{method} /quit HTTP/1.1\r\nHost: x\r\n{headers}Content-Length: 0\r\n\r\n".encode())
        await writer.drain()
        resp = await reader.read()
        writer.close()
        return int(resp.split()[1])

    async def test_needs_post_and_the_header(self) -> None:
        self.assertEqual(await self.http("GET", "X-Lumitron: quit\r\n"), 403)
        self.assertEqual(await self.http("POST"), 403)
        self.assertEqual(await self.http("POST", "X-Lumitron: other\r\n"), 403)
        self.assertEqual(await self.http("POST", "X-Lumitron: quit\r\nOrigin: http://evil.example\r\n"), 403)
        await asyncio.sleep(0.2)
        self.assertFalse(self.d._stop_event.is_set())

    async def test_stops_the_daemon(self) -> None:
        self.assertEqual(await self.http("POST", "X-Lumitron: quit\r\n"), 200)
        await asyncio.wait_for(self.d._stop_event.wait(), 2)


if __name__ == "__main__":
    unittest.main()
