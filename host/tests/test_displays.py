"""displays/: the Display protocol, backend registry, `none` backend, capability gating, profile format."""

from __future__ import annotations

import asyncio
import inspect
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import lumitron_host.displays.lg_webos as lg_webos
from lumitron_host.config import AppConfig, DisplayConfig, TVConfig
from lumitron_host.daemon import LGC6Daemon
from lumitron_host.displays import (
    CAPABILITY_METHODS,
    Capability,
    Display,
    DisplayUnsupported,
    available_backends,
    create_display,
    register_backend,
    resolve_backend_name,
)
from lumitron_host.displays.base import DisplayBase, missing_methods
from lumitron_host.displays.ddcci import DDCCIDisplay, DDCWorker, enumerate_monitors
from lumitron_host.displays.lg_webos import LG_WEBOS_CAPABILITIES, LGWebOSDisplay
from lumitron_host.displays.none import NoneDisplay
from lumitron_host.displays.profile import (
    EDIDInfo,
    ProfileError,
    best_match,
    load_profile,
    parse_profile,
    shipped_profiles,
)

TV = TVConfig(ip="192.0.2.1", mac="00:11:22:33:44:55", pc_input="HDMI_1")


def cfg_with(backend: str = "auto", ip: str = "") -> AppConfig:
    cfg = AppConfig(config_path=Path("/nonexistent/config.toml"))
    cfg.display = DisplayConfig(backend=backend)
    cfg.tv = TVConfig(ip=ip)
    return cfg


class RecordingTransport:
    def __init__(self, reply: dict | None = None, exc: Exception | None = None):
        self.calls: list[tuple[str, dict | None, float]] = []
        self.reply = reply or {}
        self.exc = exc

    async def __call__(self, uri, payload=None, timeout_s=3.0):
        self.calls.append((uri, payload, timeout_s))
        if self.exc:
            raise self.exc
        return self.reply


class ProtocolTests(unittest.TestCase):
    def test_capability_names_follow_roadmap(self):
        self.assertEqual(
            {c.value for c in Capability},
            {"panel_blank", "standby", "wake_wol", "brightness", "input_read", "input_switch", "volume", "notify"},
        )
        self.assertEqual(set(CAPABILITY_METHODS), set(Capability))

    def test_backends_satisfy_protocol(self):
        for d in (NoneDisplay(), LGWebOSDisplay(TV), LGWebOSDisplay(TVConfig())):
            self.assertIsInstance(d, Display)

    def test_declared_capabilities_are_implemented(self):
        self.assertEqual(missing_methods(LGWebOSDisplay, LG_WEBOS_CAPABILITIES), [])
        self.assertEqual(missing_methods(NoneDisplay, NoneDisplay.capabilities), [])
        self.assertEqual(missing_methods(DisplayBase, {Capability.VOLUME}), [
            "volume:get_volume", "volume:set_mute", "volume:set_volume",
        ])

    def test_methods_are_coroutines(self):
        for meth in {m for ms in CAPABILITY_METHODS.values() for m in ms} | {"close"}:
            self.assertTrue(inspect.iscoroutinefunction(getattr(DisplayBase, meth)), meth)
            self.assertTrue(inspect.iscoroutinefunction(getattr(LGWebOSDisplay, meth)), meth)


class NoneBackendTests(unittest.IsolatedAsyncioTestCase):
    async def test_declares_nothing_and_refuses_everything(self):
        d = NoneDisplay()
        self.assertEqual(d.name, "none")
        self.assertEqual(d.capabilities, frozenset())
        for cap in Capability:
            self.assertFalse(d.has(cap))
        calls = [
            d.panel_off(), d.panel_on(), d.standby(), d.wake(), d.get_brightness(), d.set_brightness(10),
            d.get_input(), d.switch_input("HDMI_1"), d.get_volume(), d.set_volume(5), d.set_mute(True),
            d.notify("hi"),
        ]
        for coro in calls:
            with self.assertRaises(DisplayUnsupported):
                await coro
        await d.close()  # no-op

    async def test_unsupported_is_not_implemented(self):
        self.assertTrue(issubclass(DisplayUnsupported, NotImplementedError))


class LGWebOSBackendTests(unittest.IsolatedAsyncioTestCase):
    def test_capabilities(self):
        self.assertEqual(LGWebOSDisplay(TV).capabilities, LG_WEBOS_CAPABILITIES)
        self.assertNotIn(Capability.BRIGHTNESS, LG_WEBOS_CAPABILITIES)  # unchanged behaviour: no OLED-light call
        self.assertEqual(LGWebOSDisplay(TVConfig()).capabilities, frozenset())  # no [tv] ip: nothing

    async def test_same_ssap_calls_as_before(self):
        t = RecordingTransport({"appId": "com.webos.app.hdmi2"})
        d = LGWebOSDisplay(TV, transport=t)
        await d.panel_off()
        await d.panel_on()
        await d.standby(timeout_s=1.5)
        self.assertEqual(await d.get_input(timeout_s=2.0), "com.webos.app.hdmi2")
        await d.switch_input("com.webos.app.hdmi1")
        await d.set_volume(150, timeout_s=2.0)
        await d.set_mute(True, timeout_s=2.0)
        await d.notify("hello")
        self.assertEqual(t.calls, [
            ("ssap://com.webos.service.tvpower/power/turnOffScreen", {"standbyMode": "active"}, 3.0),
            ("ssap://com.webos.service.tvpower/power/turnOnScreen", {"standbyMode": "active"}, 3.0),
            ("ssap://system/turnOff", None, 1.5),
            ("ssap://com.webos.applicationManager/getForegroundAppInfo", None, 2.0),
            ("ssap://tv/switchInput", {"inputId": "HDMI_1"}, 3.0),
            ("ssap://audio/setVolume", {"volume": 100}, 2.0),
            ("ssap://audio/setMute", {"mute": True}, 2.0),
            ("ssap://system.notifications/createToast", {"message": "hello"}, 3.0),
        ])

    async def test_get_volume_parses_volume_status(self):
        t = RecordingTransport({"volumeStatus": {"volume": 12, "muteStatus": False, "soundOutput": "tv_speaker"}})
        v = await LGWebOSDisplay(TV, transport=t).get_volume()
        self.assertEqual((v["volume"], v["muted"], v["soundOutput"]), (12, False, "tv_speaker"))

    async def test_transport_errors_propagate_unchanged(self):
        # The daemon matches "401" (webOS 26 turnOffScreen restriction) and TimeoutError (no-ack turnOff).
        d = LGWebOSDisplay(TV, transport=RecordingTransport(exc=RuntimeError("401 insufficient permissions")))
        with self.assertRaisesRegex(RuntimeError, "401"):
            await d.panel_off()
        d = LGWebOSDisplay(TV, transport=RecordingTransport(exc=TimeoutError()))
        with self.assertRaises(TimeoutError):
            await d.standby()

    async def test_default_transport_uses_a_fresh_client(self):
        seen = []

        class FakeClient:
            def __init__(self, tv_cfg, key_path):
                seen.append(tv_cfg.ip)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return None

            async def request(self, uri, payload=None, timeout_s=5.0):
                seen.append((uri, payload, timeout_s))
                return {}

        with mock.patch("lumitron_host.webos.WebOSClient", FakeClient):  # patched through the shim alias
            await LGWebOSDisplay(TV).notify("x")
        self.assertEqual(seen, ["192.0.2.1", ("ssap://system.notifications/createToast", {"message": "x"}, 3.0)])

    async def test_wake_delegates_to_wake_and_wait(self):
        wake = mock.AsyncMock(return_value=True)
        with mock.patch("lumitron_host.webos.wake_and_wait", wake):
            self.assertTrue(await LGWebOSDisplay(TV).wake(switch_input=False, max_wait_s=7.0))
        wake.assert_awaited_once_with(TV, mock.ANY, switch_input=False, max_wait_s=7.0)


class ShimTests(unittest.TestCase):
    def test_webos_is_an_alias(self):
        import lumitron_host.webos as webos
        from lumitron_host import webos as webos2

        self.assertIs(webos, lg_webos)
        self.assertIs(webos2, lg_webos)
        from lumitron_host.webos import WebOSClient, wake_and_wait  # old import paths keep working

        self.assertIs(WebOSClient, lg_webos.WebOSClient)
        self.assertIs(wake_and_wait, lg_webos.wake_and_wait)


class RegistryTests(unittest.TestCase):
    def test_builtins(self):
        self.assertEqual(available_backends(), ("lg_webos", "none"))

    def test_auto_follows_tv_ip(self):
        self.assertEqual(resolve_backend_name(cfg_with("auto", "192.0.2.1")), "lg_webos")
        self.assertEqual(resolve_backend_name(cfg_with("auto", "")), "none")
        self.assertEqual(resolve_backend_name(cfg_with("", "")), "none")

    def test_explicit_backends(self):
        self.assertEqual(resolve_backend_name(cfg_with("none", "192.0.2.1")), "none")
        self.assertEqual(resolve_backend_name(cfg_with(" LG_WebOS ", "")), "lg_webos")

    def test_unknown_backend_warns_and_falls_back_to_auto(self):
        with self.assertLogs("lumitron_host.displays", "WARNING"):
            self.assertEqual(resolve_backend_name(cfg_with("ddcci", "192.0.2.1")), "lg_webos")

    def test_create_display(self):
        transport = RecordingTransport()
        d = create_display(cfg_with("auto", "192.0.2.1"), transport=transport)
        self.assertIsInstance(d, LGWebOSDisplay)
        self.assertIs(d._transport, transport)
        # backend-specific kwargs are ignored by backends that don't use them
        self.assertIsInstance(create_display(cfg_with("auto", ""), transport=transport), NoneDisplay)
        self.assertIsInstance(create_display(cfg_with("none", "192.0.2.1"), transport=transport), NoneDisplay)

    def test_explicit_lg_webos_without_ip_has_no_capabilities(self):
        with self.assertLogs("lumitron_host.displays", "WARNING"):
            d = create_display(cfg_with("lg_webos", ""))
        self.assertEqual(d.name, "lg_webos")
        self.assertEqual(d.capabilities, frozenset())

    def test_register_rejects_reserved_names(self):
        for bad in ("auto", "", "  "):
            with self.assertRaises(ValueError):
                register_backend(bad, lambda cfg, **kw: NoneDisplay())


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "config.toml"

    def test_existing_config_without_display_section_keeps_lg_webos(self):
        self.path.write_text('[tv]\nip = "192.0.2.1"\nmac = "00:11:22:33:44:55"\n', encoding="utf-8")
        cfg = AppConfig.load(self.path)
        self.assertEqual(cfg.display.backend, "auto")
        self.assertEqual(resolve_backend_name(cfg), "lg_webos")

    def test_fresh_install_without_tv_gets_none(self):
        cfg = AppConfig.load(self.path)  # writes defaults
        self.assertIn('[display]\n', self.path.read_text(encoding="utf-8"))
        self.assertIn('backend = "auto"', self.path.read_text(encoding="utf-8"))
        self.assertEqual(resolve_backend_name(cfg), "none")
        # Setting [tv] ip later turns the TV on without touching [display]
        text = self.path.read_text(encoding="utf-8").replace('ip = ""', 'ip = "192.0.2.1"', 1)
        self.path.write_text(text, encoding="utf-8")
        self.assertEqual(resolve_backend_name(AppConfig.load(self.path)), "lg_webos")

    def test_round_trip_and_normalisation(self):
        self.path.write_text('[display]\nbackend = " None "\nprofile = "omen"\nmonitor = "DP-1"\n', encoding="utf-8")
        cfg = AppConfig.load(self.path)
        self.assertEqual(cfg.display, DisplayConfig(backend="none", profile="omen", monitor="DP-1"))
        cfg.save()
        self.assertEqual(AppConfig.load(self.path).display, cfg.display)


class FakeDisplayMgr:
    def __init__(self):
        self.events: list[str] = []

    async def blackout(self):
        self.events.append("blackout")

    async def restore(self):
        self.events.append("restore")


class FakeDisplay(DisplayBase):
    name = "fake"

    def __init__(self, caps):
        self.capabilities = frozenset(caps)
        self.calls: list[str] = []

    async def panel_off(self, timeout_s=3.0):
        self.calls.append("panel_off")

    async def panel_on(self, timeout_s=3.0):
        self.calls.append("panel_on")

    async def standby(self, timeout_s=1.5):
        self.calls.append("standby")

    async def wake(self, *, switch_input=True, max_wait_s=20.0):
        self.calls.append("wake")
        return True

    async def notify(self, message, timeout_s=3.0):
        self.calls.append("notify")


class DaemonGatingTests(unittest.IsolatedAsyncioTestCase):
    """The daemon only touches the display through declared capabilities."""

    def daemon(self, display) -> LGC6Daemon:
        d = LGC6Daemon.__new__(LGC6Daemon)  # no buses, HTTP or TV loop: only the gated helpers are under test
        d.cfg = SimpleNamespace(
            tv=TVConfig(),
            power=SimpleNamespace(input_aware=False, switch_input_on_wake=True),
        )
        d.display = display
        d.display_mgr = FakeDisplayMgr()
        d._tv_lock = asyncio.Lock()
        d.panel_off_by_daemon = False
        d.panel_off_reason = None
        d.suspending = False
        d._use_oled_black_fallback = False
        d._oled_black_active = False
        d.tv_power_on = False
        d.corner_parked = True
        d.standby_by_corner = False
        d.current_app_id = ""
        return d

    async def test_none_backend_never_blanks_the_desktop_or_wakes(self):
        d = self.daemon(NoneDisplay())
        await d._turn_panel_off("idle")
        await d._turn_panel_on("activity")
        await d._power_off_tv("suspend")
        self.assertFalse(await d._wake_tv("resume"))
        await d._on_corner_standby()
        self.assertEqual(d.display_mgr.events, [])
        self.assertFalse(d.panel_off_by_daemon)
        self.assertFalse(d.standby_by_corner)

    async def test_alert_skips_toast_without_notify(self):
        d = self.daemon(NoneDisplay())
        d.get_presence_info = lambda: {"present": False, "presence": "away"}

        async def desktop(title, body):
            return True  # oslayer Notifier contract: True when a desktop channel exists

        d._send_desktop_notification = desktop
        self.assertEqual((await d._send_smart_alert("hi"))["channels"], ["desktop"])

    async def test_declared_capabilities_are_used(self):
        disp = FakeDisplay({Capability.PANEL_BLANK, Capability.STANDBY, Capability.WAKE_WOL, Capability.NOTIFY})
        d = self.daemon(disp)
        await d._turn_panel_off("idle")
        self.assertTrue(d.panel_off_by_daemon)
        await d._turn_panel_on("activity")
        await d._power_off_tv("hud_button")
        self.assertTrue(await d._wake_tv("resume"))
        self.assertEqual(disp.calls, ["panel_off", "panel_on", "standby", "wake"])
        self.assertEqual(d.display_mgr.events, [])  # webOS path worked: no compositor blackout

    async def test_panel_blank_only_display_skips_standby(self):
        disp = FakeDisplay({Capability.PANEL_BLANK})
        d = self.daemon(disp)
        await d._power_off_tv("suspend")
        self.assertFalse(await d._wake_tv("resume"))
        await d._turn_panel_off("lock")
        self.assertEqual(disp.calls, ["panel_off"])


class ProfileTests(unittest.TestCase):
    FULL = {
        "schema": 1,
        "name": "Test monitor",
        "match": {"manufacturer": "hpn", "model": "OMEN 27*", "product_code": 0x1234},
        "ddc": {"ack_delay_ms": 40},
        "capabilities": {"standby": False},
        "vcp": {
            "brightness": {"code": 0x10},
            "input": {"code": 0x60, "mask": 0xFF, "values": {"HDMI_1": 0x11, "DP_1": 0x0F}},
            "power": {"code": 0xD6, "on": 1, "standby": 4},
            "extra": {"pixel_refresh": 0xE0},
        },
    }

    def test_parse_full(self):
        p = parse_profile(self.FULL)
        self.assertEqual(p.ddc.ack_delay_ms, 40)
        self.assertEqual(p.ddc.debounce_ms, 150)  # default
        self.assertIsNone(p.brightness.max)  # monitor-reported max
        self.assertEqual(p.input.values["DP_1"], 0x0F)
        self.assertEqual(p.extra, {"pixel_refresh": 0xE0})
        self.assertEqual(
            p.capabilities,
            frozenset({Capability.BRIGHTNESS, Capability.INPUT_READ, Capability.INPUT_SWITCH}),  # standby overridden
        )

    def test_match(self):
        p = parse_profile(self.FULL)
        self.assertTrue(p.match.matches(EDIDInfo(manufacturer="HPN", product_code=0x1234, model="omen 27qs  ")))
        self.assertFalse(p.match.matches(EDIDInfo(manufacturer="HPN", product_code=0x9999, model="OMEN 27qs")))
        self.assertFalse(p.match.matches(EDIDInfo(manufacturer="DEL", product_code=0x1234, model="OMEN 27qs")))
        generic = shipped_profiles()
        self.assertEqual([g.name for g in generic], ["Generic DDC/CI"])
        self.assertEqual(generic[0].capabilities, frozenset({Capability.BRIGHTNESS}))
        edid = EDIDInfo(manufacturer="HPN", product_code=0x1234, model="OMEN 27qs")
        self.assertIs(best_match(generic + [p], edid), p)  # more specific wins
        self.assertIs(best_match(generic + [p], EDIDInfo(manufacturer="DEL")), generic[0])
        star = parse_profile({"name": "any", "match": {"model": "*"}})
        self.assertEqual(star.match.specificity, 0)  # a bare wildcard doesn't outrank the generic profile
        self.assertIs(best_match(generic + [star], EDIDInfo(model="x")), generic[0])

    def test_errors(self):
        for bad in (
            {"name": "x", "schema": 2},
            {"schema": 1},
            {"name": "x", "vcp": {"brightness": {"code": "0x10"}}},
            {"name": "x", "vcp": {"brightness": {"code": 0x1FF}}},
            {"name": "x", "capabilities": {"teleport": True}},
            {"name": "x", "capabilities": {"standby": "no"}},
            {"name": "x", "match": "HPN"},
            {"name": "x", "schema": True},
            {"name": "x", "schema": 1.0},
            {"name": "x", "match": {"manufacturer": 123}},
            {"name": "x", "vcp": {"brightness": {"code": 0x10, "min": 50, "max": 50}}},
            {"name": "x", "ddc": {"retries": 5000}},
            {"name": "x", "capabilities": {"standby": True}},
            {"name": "x", "capabilities": {"notify": True}},
        ):
            with self.assertRaises(ProfileError, msg=bad):
                parse_profile(bad)

    def test_load_profile_reports_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.toml"
            path.write_text("name = \n", encoding="utf-8")
            with self.assertRaisesRegex(ProfileError, "bad.toml"):
                load_profile(path)


class DDCSkeletonTests(unittest.TestCase):
    def test_stubs_raise_not_implemented(self):
        prof = shipped_profiles()[0]
        with self.assertRaises(NotImplementedError):
            DDCCIDisplay(EDIDInfo(), prof)
        with self.assertRaises(NotImplementedError):
            DDCWorker(object(), prof)
        with self.assertRaises(NotImplementedError):
            enumerate_monitors()
        self.assertNotIn("ddcci", available_backends())


class CliGateTests(unittest.TestCase):
    def test_explicit_none_disables_tv_commands(self):
        from lumitron_host import cli

        with mock.patch("builtins.print") as out:
            self.assertTrue(cli._tv_disabled_by_backend(cfg_with("none", "192.0.2.1")))
        self.assertIn("backend = 'none'", out.call_args[0][0])
        self.assertFalse(cli._tv_disabled_by_backend(cfg_with("auto", "")))  # old "No TV configured" path
        self.assertFalse(cli._tv_disabled_by_backend(cfg_with("auto", "192.0.2.1")))
        with mock.patch("builtins.print"):
            self.assertTrue(cli._tv_disabled_by_backend(cfg_with("none", "")))  # explicit none, no ip

    def test_status_with_explicit_none_succeeds(self):
        from lumitron_host import cli

        with mock.patch("builtins.print"), mock.patch.object(cli.urllib.request, "urlopen", side_effect=OSError):
            self.assertEqual(asyncio.run(cli._run_status(cfg_with("none", ""))), 0)


class FakeWriter:
    def __init__(self):
        self.data = b""

    def write(self, b):
        self.data += b

    async def drain(self):
        return None

    def close(self):
        return None

    async def wait_closed(self):
        return None

    def is_closing(self):
        return False

    def get_extra_info(self, *_a, **_kw):
        return None


class VolumeDisplay(FakeDisplay):
    async def set_volume(self, level, timeout_s=2.0):
        self.calls.append(f"set_volume:{level}")

    async def set_mute(self, muted, timeout_s=2.0):
        self.calls.append(f"set_mute:{muted}")

    async def get_input(self, timeout_s=2.0):
        self.calls.append("get_input")
        return "com.webos.app.hdmi2"


class DaemonHttpAndInputTests(unittest.IsolatedAsyncioTestCase):
    daemon = DaemonGatingTests.daemon

    async def http(self, d, target: str) -> tuple[str, dict]:
        reader = asyncio.StreamReader()
        reader.feed_data(f"GET {target} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        reader.feed_eof()
        w = FakeWriter()
        await d._handle_http_client(reader, w)
        head, _, body = w.data.decode().partition("\r\n\r\n")
        return head.splitlines()[0], json.loads(body)

    async def test_tv_endpoints_answer_409_without_capability(self):
        d = self.daemon(NoneDisplay())
        for target in ("/tv/volume?level=5", "/tv/mute?muted=1", "/tv/standby"):
            line, body = await self.http(d, target)
            self.assertIn("409", line, target)
            self.assertEqual(body, {"error": "unsupported", "backend": "none"})

    async def test_tv_volume_goes_through_display(self):
        disp = VolumeDisplay({Capability.VOLUME})
        d = self.daemon(disp)
        d.tv_volume = d.tv_muted = None
        line, body = await self.http(d, "/tv/volume?level=150")
        self.assertIn("200", line)
        self.assertEqual(body, {"volume": 100})
        await self.http(d, "/tv/mute?muted=0")
        self.assertEqual(disp.calls, ["set_volume:100", "set_mute:False"])
        line, _ = await self.http(d, "/tv/standby")  # volume-only display: no standby
        self.assertIn("409", line)

    async def test_input_aware_reads_input_only_with_input_read(self):
        for caps, expect_calls, expect in (
            ({Capability.PANEL_BLANK, Capability.INPUT_READ}, ["get_input"], False),  # on HDMI_2, pc is HDMI_1
            ({Capability.PANEL_BLANK}, [], True),
        ):
            disp = VolumeDisplay(caps)
            d = self.daemon(disp)
            d.cfg.power.input_aware = True
            d.cfg.tv = TVConfig(ip="192.0.2.1", pc_input="HDMI_1")
            self.assertEqual(await d._should_affect_tv(), expect)
            self.assertEqual(disp.calls, expect_calls)

    async def test_alert_toasts_with_notify(self):
        disp = FakeDisplay({Capability.NOTIFY})
        d = self.daemon(disp)
        d.get_presence_info = lambda: {"present": False, "presence": "away"}

        async def desktop(title, body):
            return True  # oslayer Notifier contract: True when a desktop channel exists

        d._send_desktop_notification = desktop
        self.assertEqual((await d._send_smart_alert("hi"))["channels"], ["desktop", "tv_toast"])
        self.assertEqual(disp.calls, ["notify"])

    async def test_no_webos_loop_for_other_backends(self):
        d = self.daemon(NoneDisplay())
        d.cfg.tv = TVConfig(ip="192.0.2.1")  # even with a TV ip, backend none opens no socket
        with mock.patch("lumitron_host.daemon.WebOSClient") as client:
            await d._tv_connection_loop()
        client.assert_not_called()


class RegisterBackendTests(unittest.TestCase):
    def test_register_and_select(self):
        from lumitron_host.displays import registry

        self.addCleanup(registry._BACKENDS.pop, "fake", None)
        register_backend(" Fake ", lambda cfg, **kw: FakeDisplay({Capability.BRIGHTNESS}))
        self.assertIn("fake", available_backends())
        d = create_display(cfg_with("fake", ""), transport=object())
        self.assertEqual(d.capabilities, frozenset({Capability.BRIGHTNESS}))


if __name__ == "__main__":
    unittest.main()
