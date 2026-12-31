"""Unit tests for the Lumitron marquee host companion (feeds, folding, UDP 5011, config, wiring, QML).

All network calls are replaced with inline fixture handlers; no test touches the network.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lumitron_host.config import AppConfig, MarqueeConfig
from lumitron_host.lumitron import MARQUEE_SCENES, Inputs, LumitronController
from lumitron_host.lumitron_config import apply_settings_patch, compile_panel_config, validate_config
from lumitron_host.marquee_feeds import (
    ACTIVE_GRACE_S,
    ALERTS_REFRESH_S,
    MAX_FEED_BYTES,
    NEWS_MAX_CHARS,
    NEWS_MAX_ITEMS,
    NEWS_MAX_AGE_S,
    NEWS_REFRESH_S,
    NWS_USER_AGENT,
    WEATHER_MAX_AGE_S,
    WEATHER_REFRESH_S,
    AlertData,
    MarqueeFeedManager,
    MarqueeItem,
    ResolvedLocation,
    WeatherData,
    build_alert_items,
    build_weather_items,
    compute_set_id,
    effective_unit,
    fetch_alerts,
    fetch_hn_headlines,
    fetch_news,
    fetch_weather,
    fold_ascii,
    is_valid_http_url,
    parse_nws_alerts,
    parse_open_meteo_geocode,
    parse_open_meteo_weather,
    parse_rss_or_atom,
    resolve_location,
    trim_text,
    wmo_to_icon_word,
)
from lumitron_host.marquee_link import (
    MARQUEE_LINK_PORT,
    MAX_DATAGRAM_BYTES,
    MAX_PARTS,
    PART_PACE_S,
    RESEND_INTERVAL_S,
    MarqueeLinkSender,
    build_clear_datagram,
    build_datagrams,
    format_item_line,
)

HAS_WEBSOCKETS = importlib.util.find_spec("websockets") is not None


class _FakeSock:
    def __init__(self) -> None:
        self.sent: list[tuple[bytes, tuple[str, int]]] = []
        self.closed = False

    def sendto(self, data: bytes, addr: tuple[str, int]) -> int:
        self.sent.append((data, addr))
        return len(data)

    def close(self) -> None:
        self.closed = True


_GEO_OK = {
    "results": [
        {
            "name": "Springfield",
            "admin1": "Illinois",
            "country_code": "US",
            "latitude": 39.7817,
            "longitude": -89.6501,
            "timezone": "America/Chicago",
        }
    ]
}

_ZIP_OK = {
    "post code": "62701",
    "country": "United States",
    "places": [
        {
            "place name": "Springfield",
            "state": "Illinois",
            "state abbreviation": "IL",
            "latitude": "39.8000",
            "longitude": "-89.6440",
        }
    ],
}

_WEATHER_OK = {
    "current": {
        "temperature_2m": 22.22,
        "apparent_temperature": 21.11,
        "weather_code": 2,
        "wind_speed_10m": 12.5,
        "is_day": 1,
    },
    "daily": {
        "temperature_2m_max": [25.56, 17.78],
        "temperature_2m_min": [16.11, 12.78],
        "weather_code": [2, 61],
        "precipitation_probability_max": [10, 70],
    },
}

_ALERTS_OK = {
    "features": [
        {
            "properties": {
                "event": "Wind Advisory",
                "severity": "Moderate",
                "ends": "2026-12-21T18:00:00-06:00",
            }
        },
        {
            "properties": {
                "event": "Severe Thunderstorm Warning",
                "severity": "Moderate",
                "ends": "2026-12-21T18:00:00-06:00",
            }
        },
        {
            "properties": {
                "event": "Severe Thunderstorm Warning",
                "severity": "Moderate",
                "ends": "2026-12-21T18:00:00-06:00",
            }
        },
        {
            "properties": {
                "event": "Tornado Warning",
                "severity": "Extreme",
                "expires": "2026-12-21T17:30:00-06:00",
            }
        },
        {
            "properties": {
                "event": "Blizzard Warning",
                "severity": "Severe",
                "ends": "2026-12-22T06:00:00-06:00",
            }
        },
    ]
}

_RSS_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Example News</title>
    <item><title>First \xe2\x80\x9cquoted\xe2\x80\x9d headline\xe2\x80\xa6</title></item>
    <item><title>First "quoted" headline...</title></item>
    <item><title>Temp hits 25\xc2\xb0C &amp; rising &lt;b&gt;fast&lt;/b&gt;</title></item>
    <item><title>Caf\xc3\xa9 opens in M\xc3\xbcnchen</title></item>
    <item><title>Four</title></item>
    <item><title>Five</title></item>
    <item><title>Six</title></item>
    <item><title>Seven</title></item>
    <item><title>Eight</title></item>
    <item><title>Nine</title></item>
    <item><title>Ten</title></item>
  </channel>
</rss>"""

_ATOM_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Example Atom</title>
  <entry><title>Atom Story One {sun}</title></entry>
  <entry><title>Atom Story Two {bogus}</title></entry>
  <entry><title>Atom Story One {sun}</title></entry>
</feed>"""


class AsciiFoldingAndTrimTests(unittest.TestCase):
    def test_fold_ascii_mappings_and_braces(self) -> None:
        raw = "“Hello”—it’s 72°… café • {sun} {unknown} {bad"
        folded = fold_ascii(raw)
        self.assertEqual(folded, '"Hello" - it\'s 72{deg}... cafe {dot} {sun} unknown bad')
        for ch in folded:
            self.assertGreaterEqual(ord(ch), 0x20)
            self.assertLessEqual(ord(ch), 0x7E)

    def test_fold_drops_emoji_and_normalizes_whitespace(self) -> None:
        self.assertEqual(fold_ascii("Hi 😀\n\tthere!"), "Hi there!")
        self.assertEqual(fold_ascii("{heart} ok }{"), "{heart} ok")

    def test_trim_text_word_boundary_and_token_safety(self) -> None:
        short = "Short headline"
        self.assertEqual(trim_text(short, 150), short)

        long_text = " ".join(["headline"] * 30)
        trimmed = trim_text(long_text, NEWS_MAX_CHARS)
        self.assertLessEqual(len(trimmed), NEWS_MAX_CHARS)
        self.assertTrue(trimmed.endswith("..."))
        self.assertTrue(trimmed.endswith("headline..."))

        tok_text = ("word " * 28) + "{pcloud} trailing words"
        t2 = trim_text(tok_text, 148)
        self.assertLessEqual(len(t2), 148)
        self.assertEqual(t2.count("{"), t2.count("}"))


class FeedParserAndFetcherTests(unittest.TestCase):
    def test_geocode_open_meteo_and_zip_fallback(self) -> None:
        calls: list[str] = []

        def fake_fetch(url: str, headers: dict, timeout: float, max_bytes: int) -> bytes:
            calls.append(url)
            if "geocoding-api.open-meteo.com" in url:
                return json.dumps({"results": []}).encode("utf-8")
            if "api.zippopotam.us/us/62701" in url:
                return json.dumps(_ZIP_OK).encode("utf-8")
            raise AssertionError(f"unexpected URL: {url}")

        loc = resolve_location("62701", fake_fetch)
        self.assertEqual(loc.name, "Springfield, IL")
        self.assertEqual(loc.country_code, "US")
        self.assertAlmostEqual(loc.lat, 39.8)
        self.assertEqual(len(calls), 2)

        # Open-Meteo hit does not call zippopotam.us
        calls.clear()
        loc2 = parse_open_meteo_geocode(_GEO_OK, "Springfield")
        assert loc2 is not None
        self.assertEqual(loc2.name, "Springfield, Illinois")
        self.assertEqual(loc2.country_code, "US")
        self.assertEqual(loc2.timezone, "America/Chicago")

        # Non-ZIP empty result raises instead of falling back to zippopotam
        def empty_fetch(url: str, *_args) -> bytes:
            calls.append(url)
            return json.dumps({"results": []}).encode("utf-8")

        with self.assertRaises(ValueError):
            resolve_location("Nowhereville", empty_fetch)
        self.assertEqual(len(calls), 1)

    def test_wmo_mapping_and_units(self) -> None:
        self.assertEqual(wmo_to_icon_word(0, True), ("sun", "Clear"))
        self.assertEqual(wmo_to_icon_word(0, False), ("moon", "Clear"))
        self.assertEqual(wmo_to_icon_word(2, True), ("pcloud", "Partly cloudy"))
        self.assertEqual(wmo_to_icon_word(45, True), ("fog", "Fog"))
        self.assertEqual(wmo_to_icon_word(61, True), ("rain", "Rain"))
        self.assertEqual(wmo_to_icon_word(73, True), ("snow", "Snow"))
        self.assertEqual(wmo_to_icon_word(95, True), ("storm", "Thunderstorm"))
        self.assertEqual(wmo_to_icon_word(999, True), ("cloud", "Unknown"))

        self.assertEqual(effective_unit("auto", "US"), "F")
        self.assertEqual(effective_unit("auto", "LR"), "F")
        self.assertEqual(effective_unit("auto", "MM"), "F")
        self.assertEqual(effective_unit("auto", "GB"), "C")
        self.assertEqual(effective_unit("c", "US"), "C")
        self.assertEqual(effective_unit("f", "DE"), "F")

    def test_weather_parse_and_items(self) -> None:
        w = parse_open_meteo_weather(_WEATHER_OK)
        items_f = build_weather_items(w, "F")
        self.assertEqual([it.kind for it in items_f], ["s", "w", "f"])
        self.assertEqual(items_f[0].text, "icon=pcloud temp=72 unit=F hi=78 lo=61")
        self.assertEqual(items_f[1].text, "{pcloud} 72{deg}F Partly cloudy, feels 70{deg}")
        self.assertEqual(items_f[2].text, "Tomorrow {rain} 64{deg}/55{deg} 70% rain")

        items_c = build_weather_items(w, "C")
        self.assertIn("unit=C", items_c[0].text)
        self.assertIn("{deg}C", items_c[1].text)

        # fetch_weather hits open-meteo forecast URL
        seen_urls: list[str] = []
        loc = ResolvedLocation("x", "Springfield, IL", 39.78, -89.65, "US", "America/Chicago")
        fetch_weather(loc, lambda u, *_a: (seen_urls.append(u), json.dumps(_WEATHER_OK).encode())[1])
        self.assertIn("api.open-meteo.com/v1/forecast", seen_urls[0])
        self.assertIn("current=temperature_2m", seen_urls[0])
        self.assertIn("daily=temperature_2m_max", seen_urls[0])

    def test_nws_alerts_headers_filtering_and_non_us(self) -> None:
        seen: list[tuple[str, dict]] = []

        def fake_fetch(url: str, headers: dict, *_a) -> bytes:
            seen.append((url, dict(headers)))
            return json.dumps(_ALERTS_OK).encode("utf-8")

        us_loc = ResolvedLocation("62701", "Springfield, IL", 39.78, -89.65, "US", "America/Chicago")
        alerts = fetch_alerts(us_loc, fake_fetch)
        self.assertEqual(len(seen), 1)
        url, hdrs = seen[0]
        self.assertIn("api.weather.gov/alerts/active", url)
        self.assertEqual(hdrs["User-Agent"], NWS_USER_AGENT)
        self.assertTrue(NWS_USER_AGENT.startswith("lumitron-host/"))
        self.assertIn("(+https://github.com/tjedwards/lumitron)", NWS_USER_AGENT)
        self.assertEqual(hdrs["Accept"], "application/geo+json")

        # Moderate Wind Advisory excluded; Severe Thunderstorm Warning deduped; Tornado & Blizzard kept
        events = [a.event for a in alerts]
        self.assertEqual(events, ["Severe Thunderstorm Warning", "Tornado Warning", "Blizzard Warning"])
        a_items = build_alert_items(alerts)
        self.assertTrue(all(it.kind == "a" and it.prio == 9 for it in a_items))
        self.assertEqual(a_items[0].text, "{warn} Severe Thunderstorm Warning until 6:00 PM")

        # Non-US location never hits NWS
        seen.clear()
        uk_loc = ResolvedLocation("London", "London, GB", 51.5, -0.12, "GB", "Europe/London")
        self.assertEqual(fetch_alerts(uk_loc, fake_fetch), [])
        self.assertEqual(seen, [])

    def test_rss_and_atom_parsing_dedupe_and_security(self) -> None:
        rss = parse_rss_or_atom(_RSS_SAMPLE, prefix="BBC:")
        self.assertEqual(len(rss), NEWS_MAX_ITEMS)
        self.assertEqual(rss[0], 'BBC: First "quoted" headline...')
        self.assertEqual(rss[1], "BBC: Temp hits 25{deg}C & rising fast")
        self.assertEqual(rss[2], "BBC: Cafe opens in Munchen")

        atom = parse_rss_or_atom(_ATOM_SAMPLE, prefix="Ars")
        self.assertEqual(atom, ["Ars: Atom Story One {sun}", "Ars: Atom Story Two bogus"])

        # Reject DOCTYPE / ENTITY
        with self.assertRaises(ValueError):
            parse_rss_or_atom(b'<!DOCTYPE foo [<!ENTITY xxe "bar">]><rss><channel/></rss>')
        with self.assertRaises(ValueError):
            parse_rss_or_atom(b'<?xml version="1.0"?><!entity a "b"><feed/>')

        # Reject oversized payload (> 512 KB)
        with self.assertRaises(ValueError):
            parse_rss_or_atom(b"<rss>" + b"a" * MAX_FEED_BYTES + b"</rss>")

        # Reject non-http/https custom URLs
        self.assertFalse(is_valid_http_url("file:///etc/passwd"))
        self.assertFalse(is_valid_http_url("ftp://example.com/feed.xml"))
        self.assertTrue(is_valid_http_url("https://example.com/feed.xml"))
        with self.assertRaises(ValueError):
            fetch_news("custom", "file:///etc/passwd", lambda *_a: b"")

    def test_hn_firebase_fetcher(self) -> None:
        def fake_fetch(url: str, *_a) -> bytes:
            if url.endswith("topstories.json"):
                return json.dumps([1, 2, 3, 4]).encode()
            if url.endswith("/1.json"):
                return json.dumps({"id": 1, "title": "First HN story", "type": "story"}).encode()
            if url.endswith("/2.json"):
                return json.dumps({"id": 2, "title": "Deleted", "deleted": True}).encode()
            if url.endswith("/3.json"):
                return json.dumps({"id": 3, "title": "First HN story"}).encode()  # dup
            if url.endswith("/4.json"):
                return json.dumps({"id": 4, "title": "Second HN — story"}).encode()
            raise AssertionError(url)

        headlines = fetch_hn_headlines(fake_fetch)
        self.assertEqual(headlines, ["HN: First HN story", "HN: Second HN - story"])

    def test_feed_manager_refresh_staleness_and_grace(self) -> None:
        now = 100.0
        calls: list[str] = []
        fail_weather = False

        def fake_fetch(url: str, *_a) -> bytes:
            calls.append(url)
            if "geocoding-api.open-meteo.com" in url:
                return json.dumps(_GEO_OK).encode()
            if "api.open-meteo.com/v1/forecast" in url:
                if fail_weather:
                    raise OSError("network down")
                return json.dumps(_WEATHER_OK).encode()
            if "api.weather.gov" in url:
                return json.dumps(_ALERTS_OK).encode()
            if "feeds.bbci.co.uk" in url:
                return _RSS_SAMPLE
            raise AssertionError(url)

        mgr = MarqueeFeedManager(http_fetch=fake_fetch, clock=lambda: now)
        params = {"weather": True, "location": "Springfield", "units": "auto", "news": "bbc", "feed_url": ""}

        # Never fetches before the scene has ever been active
        self.assertFalse(mgr.refresh(params, active=False))
        self.assertEqual(calls, [])

        # Active fetch loads geo, weather, alerts, news
        self.assertTrue(mgr.refresh(params, active=True))
        self.assertEqual(len(calls), 4)
        st = mgr.get_status(params)
        self.assertEqual(st["weather"]["status"], "ok")
        self.assertEqual(st["weather"]["place"], "Springfield, Illinois")
        self.assertEqual(st["alerts"]["status"], "ok")
        self.assertEqual(st["alerts"]["count"], 3)
        self.assertEqual(st["news"]["status"], "ok")
        self.assertEqual(st["news"]["count"], 8)

        # Within refresh intervals: no new HTTP calls
        calls.clear()
        now += 60.0
        self.assertFalse(mgr.refresh(params, active=True))
        self.assertEqual(calls, [])

        # Alerts refresh at 5 min (still within grace after leaving scene)
        now += ALERTS_REFRESH_S
        mgr.refresh(params, active=False)
        self.assertEqual(len(calls), 1)
        self.assertIn("api.weather.gov", calls[0])

        # Beyond 10 min inactive grace: stops fetching
        calls.clear()
        now += ACTIVE_GRACE_S + WEATHER_REFRESH_S
        self.assertFalse(mgr.refresh(params, active=False))
        self.assertEqual(calls, [])

        # Active again: weather failure keeps last-good until > 2 h stale
        fail_weather = True
        mgr.refresh(params, active=True)
        st2 = mgr.get_status(params)
        self.assertEqual(st2["weather"]["status"], "error")
        self.assertFalse(st2["weather"]["stale"])
        self.assertTrue(any(it.kind == "w" for it in mgr.get_items(params)))

        # Past WEATHER_MAX_AGE_S (2 h) drops weather; past NEWS_MAX_AGE_S (6 h) drops news
        now += WEATHER_MAX_AGE_S + 10.0
        items_after_2h = mgr.get_items(params)
        self.assertFalse(any(it.kind == "w" for it in items_after_2h))
        self.assertTrue(any(it.kind == "n" for it in items_after_2h))
        self.assertTrue(mgr.get_status(params)["weather"]["stale"])

        now += NEWS_MAX_AGE_S + 10.0
        self.assertEqual(mgr.get_items(params), [])
        self.assertTrue(mgr.get_status(params)["news"]["stale"])

        # Changing location clears old weather immediately
        fail_weather = False
        params_new = dict(params, location="London")
        self.assertEqual(mgr.get_items(params_new), [])


class MarqueeWirePacketTests(unittest.TestCase):
    def test_set_id_stable_and_range(self) -> None:
        items = [
            MarqueeItem("s", 0, 7200, "icon=pcloud temp=72 unit=F hi=78 lo=61"),
            MarqueeItem("w", 0, 7200, "{pcloud} 72{deg}F Partly cloudy"),
        ]
        sid1 = compute_set_id(items)
        sid2 = compute_set_id(items)
        self.assertEqual(sid1, sid2)
        self.assertGreaterEqual(sid1, 1)
        self.assertLessEqual(sid1, 65535)

        sid3 = compute_set_id(items + [MarqueeItem("n", 0, 21600, "BBC: News")])
        self.assertNotEqual(sid1, sid3)

    def test_single_clear_and_multipart_splitting(self) -> None:
        clr = build_clear_datagram(42)
        self.assertEqual(clr, b"Q 1 42 0 0\n")

        sid_empty, pkts_empty = build_datagrams([])
        self.assertGreaterEqual(sid_empty, 1)
        self.assertEqual(pkts_empty, [f"Q 1 {sid_empty} 0 0\n".encode("ascii")])

        # 20 items x ~150 bytes forces multiple <= 1200-byte parts
        many = [MarqueeItem("n", 0, 21600, f"Headline {i:02d} " + ("x" * 130)) for i in range(20)]
        sid, pkts = build_datagrams(many)
        self.assertGreater(len(pkts), 1)
        self.assertLessEqual(len(pkts), MAX_PARTS)
        for idx, pkt in enumerate(pkts):
            self.assertLessEqual(len(pkt), MAX_DATAGRAM_BYTES)
            lines = pkt.decode("ascii").splitlines()
            self.assertEqual(lines[0], f"Q 1 {sid} {idx} {len(pkts)}")
            self.assertTrue(pkt.endswith(b"\n"))

    def test_item_line_sanitizes_and_caps_at_160_bytes(self) -> None:
        line = format_item_line(MarqueeItem("n", 15, 999999, "a" * 200))
        assert line is not None
        decoded = line.decode("ascii").rstrip("\n")
        kind, prio, ttl, text = decoded.split(" ", 3)
        self.assertEqual((kind, prio, ttl), ("n", "9", "86400"))
        self.assertEqual(len(text), 160)

        self.assertIsNone(format_item_line(MarqueeItem("BAD", 0, 60, "hi")))
        self.assertIsNone(format_item_line(MarqueeItem("n", 0, 60, "\x01\x02")))


class MarqueeLinkSenderTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_change_scene_seq_resend_pacing_and_clear(self) -> None:
        now = 10.0
        sleeps: list[float] = []
        sock = _FakeSock()
        params = {"weather": True, "location": "Springfield", "units": "auto", "news": "bbc", "feed_url": ""}
        scene_seq = 1
        allow_news = True

        def fake_fetch(url: str, *_a) -> bytes:
            if "geocoding-api.open-meteo.com" in url:
                return json.dumps(_GEO_OK).encode()
            if "api.open-meteo.com/v1/forecast" in url:
                return json.dumps(_WEATHER_OK).encode()
            if "api.weather.gov" in url:
                return json.dumps(_ALERTS_OK).encode()
            if "feeds.bbci.co.uk" in url:
                return _RSS_SAMPLE if allow_news else b"<rss><channel></channel></rss>"
            raise AssertionError(url)

        async def fake_sleep(d: float) -> None:
            sleeps.append(d)

        feeds = MarqueeFeedManager(http_fetch=fake_fetch, clock=lambda: now)
        sender = MarqueeLinkSender(
            feeds,
            MarqueeConfig(enabled=True),
            port=MARQUEE_LINK_PORT,
            get_params=lambda: params,
            get_scene_seq=lambda: scene_seq,
            socket_factory=lambda: sock,
            clock=lambda: now,
            sleep_fn=fake_sleep,
        )
        sender.enabled = True
        sender.host = "127.0.0.1"
        sender._open_socket()

        # First tick sends initial full set (likely multi-part -> 20 ms pacing)
        self.assertTrue(await sender.tick(now=now))
        sent_after_first = len(sock.sent)
        self.assertGreaterEqual(sent_after_first, 1)
        self.assertEqual(sock.sent[0][1], ("127.0.0.1", MARQUEE_LINK_PORT))
        if sent_after_first > 1:
            self.assertIn(PART_PACE_S, sleeps)

        # Immediate repeat tick with unchanged content/seq does not resend
        now += 1.0
        self.assertFalse(await sender.tick(now=now))
        self.assertEqual(len(sock.sent), sent_after_first)

        # scene_seq change triggers immediate resend
        scene_seq = 2
        now += 1.0
        self.assertTrue(await sender.tick(now=now))
        sent_after_seq = len(sock.sent)
        self.assertGreater(sent_after_seq, sent_after_first)

        # After 20 s, periodic resend fires
        now += RESEND_INTERVAL_S
        self.assertTrue(await sender.tick(now=now))
        sent_after_resend = len(sock.sent)
        self.assertGreater(sent_after_resend, sent_after_seq)

        # Turning off weather + news sends a clear datagram (parts == 0) with a different set_id
        prev_sid = sender.last_set_id
        params["weather"] = False
        params["news"] = "off"
        now += 1.0
        self.assertTrue(await sender.tick(now=now))
        clr_pkt = sock.sent[-1][0].decode("ascii").strip()
        self.assertTrue(clr_pkt.endswith(" 0 0"))
        self.assertNotEqual(sender.last_set_id, prev_sid)

        await sender.stop()
        self.assertTrue(sock.closed)

    async def test_pause_resume_and_disabled(self) -> None:
        sock = _FakeSock()
        sender = MarqueeLinkSender(
            MarqueeFeedManager(http_fetch=lambda *_a: b""),
            MarqueeConfig(enabled=True),
            socket_factory=lambda: sock,
        )
        await sender.start("127.0.0.1")
        self.assertTrue(sender.enabled)
        sender.set_paused(True)
        self.assertTrue(sender.paused)
        self.assertFalse(sender.get_state()["active"])
        sender.set_paused(False)
        self.assertFalse(sender.paused)
        self.assertTrue(sender.get_state()["active"])
        await sender.stop()

        disabled = MarqueeLinkSender(
            MarqueeFeedManager(http_fetch=lambda *_a: b""),
            MarqueeConfig(enabled=False),
            socket_factory=lambda: sock,
        )
        await disabled.start("127.0.0.1")
        self.assertFalse(disabled.enabled)


class ConfigAndControllerTests(unittest.IsolatedAsyncioTestCase):
    def test_config_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.toml"
            cfg = AppConfig.load(p)
            self.assertTrue(cfg.marquee.enabled)

            custom = AppConfig(config_path=p, marquee=MarqueeConfig(enabled=False))
            custom.save()
            reloaded = AppConfig.load(p)
            self.assertFalse(reloaded.marquee.enabled)

    def test_compile_strips_host_only_marquee_params(self) -> None:
        raw = {
            "selection": {"scene": "marquee"},
            "scenes": {
                "marquee": {
                    "brightness": 0.9,
                    "params": {
                        "location": "62701",
                        "feed_url": "https://example.com/private.xml",
                        "units": "f",
                        "message": "Hello {sun}",
                    },
                },
                "aurora": {"params": {"location": "keep-other-scenes"}},
            },
        }
        compiled = compile_panel_config(raw)
        self.assertEqual(
            compiled["scenes"]["marquee"],
            {
                "brightness": 0.9,
                "params": {
                    "feed_url": "https://example.com/private.xml",
                    "units": "f",
                    "message": "Hello {sun}",
                },
            },
        )
        # Original dict is not mutated
        self.assertIn("location", raw["scenes"]["marquee"]["params"])
        self.assertIn("feed_url", raw["scenes"]["marquee"]["params"])
        # Other scenes untouched
        self.assertEqual(compiled["scenes"]["aurora"]["params"]["location"], "keep-other-scenes")

        # When only host-only params existed, params (and empty scene entry) are dropped
        only_host = {"scenes": {"marquee": {"params": {"location": "62701"}}}}
        self.assertNotIn("scenes", compile_panel_config(only_host))

        # Host-side validation accepts text/string params
        self.assertEqual(validate_config(raw), [])
        patched, errs = apply_settings_patch(raw, {"scenes": {"marquee": {"params": {"location": "90210"}}}})
        self.assertEqual(errs, [])
        self.assertEqual(patched["scenes"]["marquee"]["params"]["location"], "90210")

    async def test_controller_wants_marquee(self) -> None:
        self.assertEqual(MARQUEE_SCENES, frozenset({"marquee"}))
        with tempfile.TemporaryDirectory() as d:
            cfg_path = Path(d) / "lumitron.json"
            state_path = Path(d) / "state.json"
            cfg_path.write_text('{"selection": {"scene": "marquee"}}', encoding="utf-8")
            ctl = LumitronController(
                lambda: Inputs(),
                config_path=cfg_path,
                state_path=state_path,
                udp_port=0,
                tcp_port=0,
            )
            wants: list[bool] = []

            async def on_want(want: bool) -> None:
                wants.append(want)

            ctl.on_marquee_want = on_want
            self.assertFalse(ctl.wants_marquee())  # no host yet
            ctl.host = "127.0.0.1"
            self.assertTrue(ctl.wants_marquee())
            await ctl._sync_marquee()
            self.assertEqual(wants, [True])

            ctl.panel = {"scene": "fire"}
            self.assertFalse(ctl.wants_marquee())
            await ctl._sync_marquee()
            self.assertEqual(wants, [True, False])

            ctl.panel = {"scene": "random", "playing": "marquee"}
            self.assertTrue(ctl.wants_marquee())
            await ctl._sync_marquee()
            self.assertEqual(wants, [True, False, True])

            await ctl.on_sleep("sleep")
            self.assertFalse(ctl.wants_marquee())
            self.assertEqual(wants[-1], False)

    @unittest.skipUnless(HAS_WEBSOCKETS, "daemon requires websockets dependency")
    async def test_daemon_marquee_wiring(self) -> None:
        from lumitron_host.daemon import LGC6Daemon

        d = LGC6Daemon.__new__(LGC6Daemon)
        d.cfg = AppConfig(marquee=MarqueeConfig(enabled=True))
        d.screen_locked = False
        d.suspending = False
        d.mouse_tracker = mock.Mock()
        d.screen_mirror = mock.Mock()
        d.lumitron = SimpleNamespace(
            host="127.0.0.1",
            panel={"scene_seq": 7},
            file=SimpleNamespace(settings={"scenes": {"marquee": {"params": {"location": "62701"}}}}),
        )
        d.marquee_link_sender = MarqueeLinkSender(
            MarqueeFeedManager(http_fetch=lambda *_a: b"{}"),
            d.cfg.marquee,
            get_params=d._marquee_params,
            get_scene_seq=d._marquee_scene_seq,
            socket_factory=_FakeSock,
        )

        self.assertEqual(d._marquee_params(), {"location": "62701"})
        self.assertEqual(d._marquee_scene_seq(), 7)

        await d._set_marquee_streaming(True)
        self.assertTrue(d.marquee_link_sender.enabled)
        d.screen_locked = True
        d._sync_mouse_pause()
        self.assertTrue(d.marquee_link_sender.paused)
        d.screen_locked = False
        d._sync_mouse_pause()
        self.assertFalse(d.marquee_link_sender.paused)
        await d._set_marquee_streaming(False)
        self.assertFalse(d.marquee_link_sender.enabled)


class QmlMarqueeInspectorTests(unittest.TestCase):
    def test_qml_declares_text_show_if_group_and_status(self) -> None:
        qml_dir = Path(__file__).resolve().parents[1] / "src" / "lumitron_host" / "qml" / "lumitron"
        mgr = (qml_dir.parents[1] / "lumitron_manager.qml").read_text(encoding="utf-8")
        insp = (qml_dir / "SceneInspector.qml").read_text(encoding="utf-8")
        store = (qml_dir / "Store.qml").read_text(encoding="utf-8")
        mq_qml = (qml_dir / "MarqueeSettings.qml").read_text(encoding="utf-8")
        self.assertIn('opt.type === "text"', insp)
        self.assertIn("maximumLength", insp)
        self.assertIn("placeholderText", insp)
        self.assertIn("showGroupHeader", insp)
        self.assertIn("marqueeStatusText", insp)
        self.assertIn("MarqueeSettings", insp)
        self.assertIn("Store.marquee", insp)
        self.assertIn("readonly property var marquee: obj(st.marquee)", store)
        self.assertIn("overlay:marquee", store)
        self.assertIn("overlay:marquee", mgr)
        self.assertIn("Store.marqueeItem", mgr)
        self.assertIn("Show marquee overlay", mq_qml)
        self.assertIn("feedStatusLines", mq_qml)
        self.assertIn("Store.patchMarquee", mq_qml)
        for token in ("nudgeKey", "align", "wave_amp", "diag_angle", "drum_mag", "card_step", "card_pan"):
            self.assertIn(token, mq_qml)
        clk_qml = (qml_dir / "ClockSettings.qml").read_text(encoding="utf-8")
        self.assertIn("nudgeKey", clk_qml)

    def test_marquee_per_mode_offsets_and_style_suboptions(self) -> None:
        from lumitron_host.lumitron_config import apply_marquee_patch, validate_marquee

        ok = {
            "style": "stacked",
            "align": "left",
            "wave_amp": 4,
            "diag_angle": -30,
            "drum_mag": 3.0,
            "card_step": 50,
            "card_pan": True,
            "offsets": {"stacked:upright:tiny:left": [-1, 0], "ticker:upright:classic:bottom": [0, 3]},
        }
        self.assertEqual(validate_marquee(ok, strict=True), [])
        for bad in (
            {"align": "justify"},
            {"wave_amp": 0},
            {"wave_amp": 6},
            {"diag_angle": 60},
            {"diag_angle": -50},
            {"drum_mag": 0.5},
            {"drum_mag": 4.0},
            {"card_step": 10},
            {"card_step": 120},
            {"card_pan": "yes"},
            {"offsets": {"k": [99, 0]}},
            {"offsets": "nope"},
        ):
            self.assertTrue(validate_marquee(bad, strict=True), bad)

        cur, errs = apply_marquee_patch({"offset": [0, 2]}, {"offsets": {"stacked:upright:tiny:left": [-1, 0]}, "offset": None})
        self.assertEqual((errs, cur), ([], {"offsets": {"stacked:upright:tiny:left": [-1, 0]}}))
        cur, errs = apply_marquee_patch(cur, {"offsets": {"ticker:upright:auto:bottom": [0, 4]}, "wave_amp": 5})
        self.assertEqual(errs, [])
        self.assertEqual(cur["offsets"], {"stacked:upright:tiny:left": [-1, 0], "ticker:upright:auto:bottom": [0, 4]})
        self.assertEqual(cur["wave_amp"], 5)
        cur, errs = apply_marquee_patch(cur, {"offsets": {"stacked:upright:tiny:left": None}})
        self.assertEqual((errs, cur["offsets"]), ([], {"ticker:upright:auto:bottom": [0, 4]}))
        cur, errs = apply_marquee_patch(cur, {"offsets": {"ticker:upright:auto:bottom": None}})
        self.assertEqual(errs, [])
        self.assertNotIn("offsets", cur)

    def test_phone_web_ui_parity_with_overlay_options(self) -> None:
        """Every user-facing Clock and Marquee overlay option must be supported by both desktop QML
        and the phone web remote (web_remote/index.html + scenes.py dynamic options)."""
        import re
        from lumitron_host.lumitron_config import CLOCK_KEYS, MARQUEE_KEYS, merge_panel_config
        from lumitron_host.marquee_feeds import NEWS_FEEDS

        root = Path(__file__).resolve().parents[2]
        qml_dir = root / "host" / "src" / "lumitron_host" / "qml" / "lumitron"
        web_html = (root / "firmware" / "web_remote" / "index.html").read_text(encoding="utf-8")
        scenes_py = (root / "firmware" / "scenes.py").read_text(encoding="utf-8")
        mq_qml = (qml_dir / "MarqueeSettings.qml").read_text(encoding="utf-8")
        clk_qml = (qml_dir / "ClockSettings.qml").read_text(encoding="utf-8")

        # Clock options: every non-legacy option in CLOCK_KEYS must appear in web_remote CLK_OPTS / offsets
        clock_ignore = {"box_pct", "offset"}
        for key in set(CLOCK_KEYS) - clock_ignore:
            self.assertIn(key, web_html, f"Clock option {key!r} missing from web_remote/index.html")
            if key not in ("behavior", "period_s", "show_s", "brightness"):
                self.assertIn(key, clk_qml, f"Clock option {key!r} missing from ClockSettings.qml")

        # Marquee options: web_remote merges scenes.py marquee options with MQ_OV_OPTS + offsets
        mq_ignore = {"offset", "fade_ms"}
        for key in set(MARQUEE_KEYS) - mq_ignore:
            self.assertIn(key, mq_qml, f"Marquee option {key!r} missing from MarqueeSettings.qml")
            in_web_or_scenes = (f'key:"{key}"' in web_html or f'"{key}"' in scenes_py or (key == "offsets" and "offsets" in web_html))
            self.assertTrue(in_web_or_scenes, f"Marquee option {key!r} missing from phone web remote / scenes.py")

        # Every news preset + hn/local/custom/off is in both MarqueeSettings.qml and scenes.py (which phone loads)
        for src in (*NEWS_FEEDS, "hn", "local", "custom", "off"):
            self.assertIn(f'"{src}"', mq_qml, f"News source {src!r} missing from MarqueeSettings.qml")
            self.assertIn(f'"{src}"', scenes_py, f"News source {src!r} missing from scenes.py (used by phone remote)")

        # Phone remote pulls marquee options dynamically from /api/scenes
        self.assertIn('sceneMeta("marquee")', web_html)
        self.assertIn("buildOptRows", web_html)
        self.assertRegex(web_html, re.compile(r'bindOv\("marquee"'))

        # merge_panel_config preserves host-only PC location when panel omits it, and adopts panel feed_url/phone edits
        host_doc = {
            "selection": {"scene": "fire", "overlays": {"marquee": {"location": "78620", "feed_url": "https://a/rss", "news": "bbc"}}},
        }
        panel_edit_other = {
            "selection": {"scene": "fire", "overlays": {"marquee": {"feed_url": "https://a/rss", "news": "npr", "card_step": 50}}},
        }
        m1 = merge_panel_config(host_doc, panel_edit_other)
        self.assertEqual(m1["selection"]["overlays"]["marquee"]["location"], "78620")
        self.assertEqual(m1["selection"]["overlays"]["marquee"]["feed_url"], "https://a/rss")
        self.assertEqual(m1["selection"]["overlays"]["marquee"]["news"], "npr")

        panel_edit_phone = {
            "selection": {"scene": "fire", "overlays": {"marquee": {"location": "10001", "feed_url": "https://b/rss", "news": "custom"}}},
        }
        m2 = merge_panel_config(host_doc, panel_edit_phone)
        self.assertEqual(m2["selection"]["overlays"]["marquee"]["location"], "10001")
        self.assertEqual(m2["selection"]["overlays"]["marquee"]["feed_url"], "https://b/rss")


if __name__ == "__main__":
    unittest.main()


class NewsSourcesTests(unittest.TestCase):
    RSS = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>%s</title>'
           b'<item><title>%s one</title></item><item><title>%s two</title></item></channel></rss>')

    def _feed(self, title, tag):
        return self.RSS % (title.encode(), tag.encode(), tag.encode())

    def test_split_feed_urls(self):
        from lumitron_host.marquee_feeds import split_feed_urls
        self.assertEqual(split_feed_urls(" https://a/x |https://b/y  https://a/x https://c https://d https://e"),
                         ["https://a/x", "https://b/y", "https://c", "https://d"])
        self.assertEqual(split_feed_urls(""), [])

    def test_multi_custom_interleaves_labels_and_survives_one_failure(self):
        feeds = {"https://one.example/rss": self._feed("The Verge - All Posts", "A"),
                 "https://two.example/rss": self._feed("", "B")}

        def fetch(url, *_a):
            if url in feeds:
                return feeds[url]
            raise OSError("down")
        out = fetch_news("custom", "https://one.example/rss | https://two.example/rss https://bad.example/x", fetch)
        self.assertEqual(out, ["The Verge: A one", "Two: B one", "The Verge: A two", "Two: B two"])
        with self.assertRaises(ValueError):
            fetch_news("custom", "https://bad.example/x", fetch)

    def test_single_custom_has_no_prefix(self):
        out = fetch_news("custom", "https://one.example/rss", lambda *_a: self._feed("X", "A"))
        self.assertEqual(out, ["A one", "A two"])

    def test_local_uses_place_name(self):
        seen = []

        def fetch(url, *_a):
            seen.append(url)
            return self._feed("Google News", "L")
        out = fetch_news("local", "", fetch, place="Springfield, IL, US")
        self.assertIn("q=%22Springfield%22", seen[0])
        self.assertEqual(out[0], "Springfield: L one")
        with self.assertRaises(ValueError):
            fetch_news("local", "", fetch, place="")

    def test_prefix_skipped_when_headline_starts_with_it(self):
        from lumitron_host.marquee_feeds import _finalize_headlines
        self.assertEqual(_finalize_headlines(["New York governor signs bill", "Mets win"], prefix="New York:"),
                         ["New York governor signs bill", "New York: Mets win"])

    def test_presets_known(self):
        from lumitron_host.marquee_feeds import NEWS_FEEDS
        for key in ("bbc", "npr", "guardian", "aljazeera", "nyt", "cnbc", "ars", "verge", "wired", "science", "espn"):
            self.assertIn(key, NEWS_FEEDS)

    def test_em_dash_spaced(self):
        self.assertEqual(fold_ascii("hate\u2014it's"), "hate - it's")

    def test_rss_fixes_bom_doctype_xhtml_gzip_autodiscover_and_location(self):
        import gzip
        from lumitron_host.marquee_feeds import _decompress_bounded, split_feed_urls

        # UTF-8 BOM + benign DOCTYPE (no ENTITY / internal subset) + Atom xhtml title
        atom_xhtml = (
            b'\xef\xbb\xbf  <?xml version="1.0" encoding="utf-8"?>\n'
            b'<!DOCTYPE feed PUBLIC "-//W3C//DTD Atom//EN" "http://example.com/atom.dtd">\n'
            b'<feed xmlns="http://www.w3.org/2005/Atom">'
            b'<entry><title type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">XHTML <b>Bold</b> Story</div></title></entry>'
            b'</feed>'
        )
        self.assertEqual(parse_rss_or_atom(atom_xhtml), ["XHTML Bold Story"])

        # Gzip decompression + bounded cap
        gz = gzip.compress(_RSS_SAMPLE)
        self.assertEqual(_decompress_bounded(gz, "gzip", MAX_FEED_BYTES), _RSS_SAMPLE)
        self.assertEqual(_decompress_bounded(gz, "", MAX_FEED_BYTES), _RSS_SAMPLE)
        with self.assertRaises(ValueError):
            _decompress_bounded(gz, "gzip", 20)

        # feed:// scheme normalized to https://
        self.assertEqual(split_feed_urls("feed://example.com/rss.xml"), ["https://example.com/rss.xml"])

        # HTML page autodiscovery follows <link rel="alternate" type="application/rss+xml">
        html_page = b'<html><head><link rel="alternate" type="application/rss+xml" href="/feed.xml"></head></html>'
        seen: list[str] = []

        def fetch(url: str, *_a) -> bytes:
            seen.append(url)
            if url == "https://blog.example/":
                return html_page
            if url == "https://blog.example/feed.xml":
                return self._feed("Blog", "Discovered")
            raise AssertionError(url)

        self.assertEqual(fetch_news("custom", "https://blog.example/", fetch), ["Discovered one", "Discovered two"])
        self.assertEqual(seen, ["https://blog.example/", "https://blog.example/feed.xml"])

        # Comma-separated location fallback ("London, UK")
        def geo_fetch(url: str, *_a) -> bytes:
            if "London%2C%20UK" in url:
                return json.dumps({"results": []}).encode()
            if "name=London&count=10" in url:
                return json.dumps({
                    "results": [
                        {"name": "London", "admin1": "Ontario", "country_code": "CA", "country": "Canada",
                         "latitude": 42.98, "longitude": -81.24, "timezone": "America/Toronto"},
                        {"name": "London", "admin1": "England", "country_code": "GB", "country": "United Kingdom",
                         "latitude": 51.51, "longitude": -0.13, "timezone": "Europe/London"},
                    ]
                }).encode()
            raise AssertionError(url)

        loc = resolve_location("London, UK", geo_fetch)
        self.assertEqual(loc.country_code, "GB")
        self.assertEqual(loc.name, "London, England")

        # Ambiguous 5-digit postal code (e.g. 78620 in France & Texas) prefers the host locale country
        def zip_multi_fetch(url: str, *_a) -> bytes:
            return json.dumps({
                "results": [
                    {"name": "L'Étang-la-Ville", "admin1": "Île-de-France Region", "country_code": "FR",
                     "latitude": 48.87, "longitude": 2.06, "timezone": "Europe/Paris"},
                    {"name": "Dripping Springs", "admin1": "Texas", "country_code": "US",
                     "latitude": 30.19, "longitude": -98.09, "timezone": "America/Chicago"},
                ]
            }).encode()

        self.assertEqual(resolve_location("78620", zip_multi_fetch, prefer_country="US").name, "Dripping Springs, Texas")
        self.assertEqual(resolve_location("78620", zip_multi_fetch, prefer_country="FR").name, "L'Étang-la-Ville, Île-de-France Region")

        # Local news propagates location resolution error instead of staying idle
        mgr = MarqueeFeedManager(http_fetch=lambda *_a: json.dumps({"results": []}).encode(), clock=lambda: 100.0)
        p = {"weather": True, "location": "NoSuchPlace", "units": "auto", "news": "local", "feed_url": ""}
        mgr.refresh(p, active=True)
        self.assertEqual(mgr.get_status(p)["news"]["status"], "error")
        self.assertIn("NoSuchPlace", mgr.get_status(p)["news"]["error"])


class MarqueeOverlayHostTests(unittest.IsolatedAsyncioTestCase):
    def test_overlay_config_compile_merge_and_validation(self) -> None:
        from lumitron_host.lumitron_config import apply_marquee_patch, merge_panel_config, validate_marquee

        self.assertEqual(validate_marquee({"anchor": "bottom", "style": "ticker", "news": "bbc"}, strict=True), [])
        self.assertTrue(validate_marquee({"anchor": "sideways"}, strict=True))
        self.assertTrue(validate_marquee({"bogus": 1}, strict=True))

        new, errs = apply_marquee_patch({"anchor": "bottom"}, {"news": "bbc", "location": "78701", "style": "wave"})
        self.assertEqual(errs, [])
        self.assertEqual(new, {"anchor": "bottom", "news": "bbc", "location": "78701", "style": "wave"})

        doc = {
            "selection": {
                "scene": "forest",
                "overlays": {
                    "marquee": {"location": "78701", "feed_url": "https://x.test/rss", "news": "custom", "anchor": "top"},
                },
            },
            "scenes": {
                "fire": {"marquee": {"location": "90210", "style": "wave"}},
            },
        }
        self.assertEqual(validate_config(doc), [])
        compiled = compile_panel_config(doc)
        self.assertEqual(
            compiled["selection"]["overlays"]["marquee"],
            {"feed_url": "https://x.test/rss", "news": "custom", "anchor": "top"},
        )
        self.assertEqual(compiled["scenes"]["fire"]["marquee"], {"style": "wave"})

        # Stripping all keys from selection.overlays.marquee still leaves {} (keeps overlay enabled!)
        only_host = {"selection": {"scene": "forest", "overlays": {"marquee": {"location": "78701"}}}}
        self.assertEqual(compile_panel_config(only_host)["selection"]["overlays"]["marquee"], {})

        # Phone config merge preserves host-only location on overlays/scene overrides while syncing feed_url
        panel_doc = {
            "selection": {
                "scene": "forest",
                "overlays": {"marquee": {"feed_url": "https://x.test/rss", "news": "custom", "anchor": "bottom"}},
            },
            "scenes": {"fire": {"marquee": {"style": "drum"}}},
        }
        merged = merge_panel_config(doc, panel_doc)
        self.assertEqual(merged["selection"]["overlays"]["marquee"]["location"], "78701")
        self.assertEqual(merged["selection"]["overlays"]["marquee"]["feed_url"], "https://x.test/rss")
        self.assertEqual(merged["selection"]["overlays"]["marquee"]["anchor"], "bottom")
        self.assertEqual(merged["scenes"]["fire"]["marquee"]["location"], "90210")

    async def test_controller_wants_marquee_for_overlay_and_rest_api(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            cfg_path = Path(d) / "lumitron.json"
            state_path = Path(d) / "state.json"
            cfg_path.write_text('{"selection": {"scene": "forest", "overlays": {"marquee": {"news": "bbc"}}}}',
                                encoding="utf-8")
            ctl = LumitronController(
                lambda: Inputs(), config_path=cfg_path, state_path=state_path, udp_port=0, tcp_port=0,
            )
            ctl.host = "127.0.0.1"
            ctl.panel = {"scene": "forest", "overlays": {"marquee": True}}
            self.assertTrue(ctl.wants_marquee())

            # Overlay off -> wants_marquee is False on forest
            await ctl.select_overlay("marquee", False)
            ctl.panel = {"scene": "forest", "overlays": {}}
            self.assertFalse(ctl.wants_marquee())

            # Turn back on -> preserves previous marquee config (news: "bbc")
            st = await ctl.select_overlay("marquee", True)
            self.assertEqual(st["desired"]["selection"]["overlays"]["marquee"]["news"], "bbc")
            self.assertTrue(ctl.wants_marquee())

            # Patch global and per-scene marquee overlay options
            code, st2 = await ctl.marquee_put({"anchor": "top", "location": "78701"})
            self.assertEqual(code, 200)
            self.assertEqual(st2["desired"]["selection"]["overlays"]["marquee"]["anchor"], "top")
            code, st3 = await ctl.marquee_put({"scene": "forest", "style": "wave"})
            self.assertEqual(code, 200)
            self.assertEqual(st3["desired"]["settings"]["scenes"]["forest"]["marquee"]["style"], "wave")
            self.assertEqual(st3["desired"]["settings"]["scenes"]["forest"]["marquee"]["anchor"], "top")
