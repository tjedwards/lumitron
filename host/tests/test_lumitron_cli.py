"""CLI tests for `lumitron lumitron` (overlay --for durations, event presence, dim --fade warning)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import unittest
from types import SimpleNamespace
from unittest import mock

from lumitron_host import cli
from lumitron_host.config import AppConfig
from lumitron_host.lumitron_config import LumitronFile, PcSettings


class _FakeClient:
    def __init__(self, calls: list[tuple[str, str, dict]]) -> None:
        self.calls = calls

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def request(self, host: str, cmd: str, **kw: object) -> dict:
        self.calls.append((host, cmd, dict(kw)))
        return {"ok": True}


class LumitronCliTests(unittest.TestCase):
    def test_overlay_for_accepts_duration_units(self) -> None:
        p = cli.build_parser()
        for raw, expected in (("90", 90.0), ("15m", 900.0), ("1h", 3600.0), ("1h30m", 5400.0)):
            args = p.parse_args(["lumitron", "overlay", "clock", "show", "--for", raw])
            self.assertEqual(args.for_s, expected)
        for bad in ("0", "-5", "nope"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                p.parse_args(["lumitron", "overlay", "clock", "show", "--for", bad])

    def test_event_presence_direct_path(self) -> None:
        p = cli.build_parser()
        calls: list[tuple[str, str, dict]] = []
        bf = LumitronFile(PcSettings(host="192.0.2.10"), None, None)

        for argv, expected_kw in (
            (["lumitron", "event", "presence"], {"name": "presence"}),
            (["lumitron", "event", "presence", "away"], {"name": "presence", "value": "away"}),
        ):
            calls.clear()
            args = p.parse_args(argv)
            with (
                mock.patch("lumitron_host.lumitron.migrate_legacy_files"),
                mock.patch("lumitron_host.lumitron.load_lumitron_file", return_value=bf),
                mock.patch("lumitron_host.lumitron.LumitronClient", lambda *_a, **_kw: _FakeClient(calls)),
                mock.patch.object(cli, "_daemon_lumitron", return_value=None),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rc = asyncio.run(cli._run_lumitron(AppConfig(), args))
            self.assertEqual(rc, 0)
            self.assertEqual(calls, [("192.0.2.10", "event", expected_kw)])

    def test_dim_fade_warns_via_daemon_and_forwards_direct(self) -> None:
        p = cli.build_parser()
        bf = LumitronFile(PcSettings(host="192.0.2.10"), None, None)
        cfg = AppConfig()

        # Daemon path with explicit --fade: prints one-line warning, does not forward fade.
        args_fade = p.parse_args(["lumitron", "dim", "50", "--fade", "250"])
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            mock.patch("lumitron_host.lumitron.migrate_legacy_files"),
            mock.patch("lumitron_host.lumitron.load_lumitron_file", return_value=bf),
            mock.patch.object(cli, "_daemon_lumitron", return_value={"enabled": True}),
            mock.patch.object(cli, "_daemon_lumitron_call", return_value=(200, {})) as call_mock,
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            rc = asyncio.run(cli._run_lumitron(cfg, args_fade))
        self.assertEqual(rc, 0)
        call_mock.assert_called_once_with(cfg, "POST", "/lumitron/dim", {"level": 0.5, "for_s": None})
        warn_lines = stderr.getvalue().strip().splitlines()
        self.assertEqual(len(warn_lines), 1)
        self.assertIn("--fade", warn_lines[0])
        self.assertIn("ignored", warn_lines[0])

        # Daemon path without --fade: no warning.
        args_default = p.parse_args(["lumitron", "dim", "50"])
        stderr = io.StringIO()
        with (
            mock.patch("lumitron_host.lumitron.migrate_legacy_files"),
            mock.patch("lumitron_host.lumitron.load_lumitron_file", return_value=bf),
            mock.patch.object(cli, "_daemon_lumitron", return_value={"enabled": True}),
            mock.patch.object(cli, "_daemon_lumitron_call", return_value=(200, {})),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(stderr),
        ):
            rc = asyncio.run(cli._run_lumitron(cfg, args_default))
        self.assertEqual(rc, 0)
        self.assertEqual(stderr.getvalue(), "")

        # Daemon path with SimpleNamespace missing fade: no error or warning.
        rc = None
        stderr = io.StringIO()
        with (
            mock.patch.object(cli, "_daemon_lumitron_call", return_value=(200, {})),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(stderr),
        ):
            rc = cli._run_lumitron_via_daemon(cfg, SimpleNamespace(level="auto"), "dim")
        self.assertEqual(rc, 0)
        self.assertEqual(stderr.getvalue(), "")

        # Direct path (daemon unreachable): forwards --fade (or defaults to 800) with no warning.
        for argv, expected_fade in (
            (["lumitron", "dim", "50", "--fade", "250"], 250),
            (["lumitron", "dim", "50"], 800),
        ):
            calls: list[tuple[str, str, dict]] = []
            stderr = io.StringIO()
            with (
                mock.patch("lumitron_host.lumitron.migrate_legacy_files"),
                mock.patch("lumitron_host.lumitron.load_lumitron_file", return_value=bf),
                mock.patch("lumitron_host.lumitron.LumitronClient", lambda *_a, **_kw: _FakeClient(calls)),
                mock.patch.object(cli, "_daemon_lumitron", return_value=None),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(stderr),
            ):
                rc = asyncio.run(cli._run_lumitron(cfg, p.parse_args(argv)))
            self.assertEqual(rc, 0)
            self.assertEqual(stderr.getvalue(), "")
            self.assertEqual(calls, [("192.0.2.10", "dim", {"level": 0.5, "fade_ms": expected_fade})])


if __name__ == "__main__":
    unittest.main()
