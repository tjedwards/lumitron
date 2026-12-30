"""Live feed fetchers and ASCII folding for the Lumitron ``marquee`` scene.

Stdlib-only (``urllib.request``, ``json``, ``xml.etree.ElementTree``, ``unicodedata``).
No network calls happen at import time or unless ``MarqueeFeedManager.refresh()`` runs
while the marquee scene is active (or within 10 minutes after it was).

HTTP is injectable via ``http_fetch(url, headers, timeout_s, max_bytes) -> bytes`` so
unit tests never touch the network.
"""

from __future__ import annotations

import gzip
import hashlib
import html
import importlib.metadata
import json
import locale
import logging
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

logger = logging.getLogger("lumitron_host.marquee_feeds")

# Refresh intervals, staleness drops, and limits (spec section 5).
WEATHER_REFRESH_S = 15 * 60
WEATHER_MAX_AGE_S = 2 * 3600
ALERTS_REFRESH_S = 5 * 60
ALERTS_MAX_AGE_S = 3600
NEWS_REFRESH_S = 10 * 60
NEWS_MAX_AGE_S = 6 * 3600
ACTIVE_GRACE_S = 10 * 60
ERROR_RETRY_S = 30.0

WEATHER_TTL_S = 7200
ALERT_TTL_S = 3600
NEWS_TTL_S = 21600

MAX_FEED_BYTES = 4 * 1024 * 1024  # 4 MB streaming cap (full-text RSS/Substack feeds often exceed 512 KB)
HTTP_TIMEOUT_S = 10.0
NEWS_MAX_ITEMS = 8
NEWS_MAX_TOTAL = 12        # cap across several custom feeds
MAX_CUSTOM_FEEDS = 4       # Feed URL may list up to this many URLs (space or | separated)
FEED_LABEL_MAX = 14
NEWS_MAX_CHARS = 150
ITEM_TEXT_MAX_BYTES = 160
MAX_WIRE_ITEMS = 32

# Known inline icon tokens (spec section 2).
KNOWN_TOKENS = frozenset({
    "sun", "moon", "cloud", "pcloud", "rain", "snow", "storm", "fog",
    "wind", "deg", "up", "down", "warn", "news", "heart", "star", "note", "dot",
})

# Countries that default to Fahrenheit under units="auto".
FAHRENHEIT_COUNTRIES = frozenset({"US", "LR", "MM"})

# Built-in official RSS feeds (spec section 5).
NEWS_FEEDS: dict[str, tuple[str, str]] = {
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
}
# "local": Google News search for the resolved weather location's place name (needs a location).
LOCAL_NEWS_URL = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
_FEED_SPLIT_RE = re.compile(r"[\s|]+")
HN_TOPSTORIES_URL = "https://hacker-news.firebaseio.com/v0/topstories.json"
HN_ITEM_URL = "https://hacker-news.firebaseio.com/v0/item/{id}.json"

# WMO weather interpretation codes -> (icon_day, icon_night, short word).
_WMO_TABLE: dict[int, tuple[str, str, str]] = {
    0: ("sun", "moon", "Clear"),
    1: ("sun", "moon", "Mostly clear"),
    2: ("pcloud", "pcloud", "Partly cloudy"),
    3: ("cloud", "cloud", "Cloudy"),
    45: ("fog", "fog", "Fog"),
    48: ("fog", "fog", "Fog"),
    51: ("rain", "rain", "Drizzle"),
    53: ("rain", "rain", "Drizzle"),
    55: ("rain", "rain", "Drizzle"),
    56: ("rain", "rain", "Freezing drizzle"),
    57: ("rain", "rain", "Freezing drizzle"),
    61: ("rain", "rain", "Rain"),
    63: ("rain", "rain", "Rain"),
    65: ("rain", "rain", "Heavy rain"),
    66: ("rain", "rain", "Freezing rain"),
    67: ("rain", "rain", "Freezing rain"),
    71: ("snow", "snow", "Snow"),
    73: ("snow", "snow", "Snow"),
    75: ("snow", "snow", "Heavy snow"),
    77: ("snow", "snow", "Snow"),
    80: ("rain", "rain", "Showers"),
    81: ("rain", "rain", "Showers"),
    82: ("rain", "rain", "Heavy showers"),
    85: ("snow", "snow", "Snow showers"),
    86: ("snow", "snow", "Snow showers"),
    95: ("storm", "storm", "Thunderstorm"),
    96: ("storm", "storm", "Storm"),
    99: ("storm", "storm", "Storm"),
}

# Pre-NFKD replacements for punctuation and symbols that NFKD drops or expands awkwardly.
_CHAR_MAP = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u201b": "'",
    "\u2032": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u201e": '"',
    "\u201f": '"',
    "\u2033": '"',
    "\u2010": "-",
    "\u2011": "-",
    "\u2012": "-",
    "\u2013": "-",
    "\u2014": " - ",
    "\u2015": " - ",
    "\u2212": "-",
    "\u2026": "...",
    "\u00b0": "{deg}",
    "\u2022": "{dot}",
    "\u00b7": "{dot}",
    "\u2023": "{dot}",
    "\u25e6": "{dot}",
    "\u00a0": " ",
    "\u202f": " ",
    "\u205f": " ",
    "\u3000": " ",
})

_TOKEN_RE = re.compile(r"\{([a-z]+)\}")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_US_ZIP_RE = re.compile(r"^\d{5}$")
_UNSAFE_XML_RE = re.compile(rb"<!ENTITY\b|<!DOCTYPE\b[^>\[]*\[", re.IGNORECASE)
_LINK_TAG_RE = re.compile(rb"<link\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(rb"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""")
_COUNTRY_ALIASES: dict[str, str] = {
    "UK": "GB",
    "USA": "US",
    "U.S.": "US",
    "U.S.A.": "US",
}

FetchFunc = Callable[[str, dict[str, str], float, int], bytes]


def _host_version() -> str:
    try:
        return importlib.metadata.version("lumitron")
    except Exception:
        return "dev"


NWS_USER_AGENT = f"lumitron-host/{_host_version()} (+https://github.com/tjedwards/lumitron)"
DEFAULT_USER_AGENT = f"lumitron-host/{_host_version()} (+https://github.com/tjedwards/lumitron)"


@dataclass(frozen=True)
class MarqueeItem:
    """One wire item for marquee stream v1 (spec section 6)."""

    kind: str   # 's', 'w', 'f', 'a', 'n', 'i'
    prio: int   # 0..9
    ttl_s: int  # 1..86400
    text: str   # printable ASCII (0x20..0x7E), <= 160 bytes


@dataclass(frozen=True)
class ResolvedLocation:
    query: str
    name: str
    lat: float
    lon: float
    country_code: str
    timezone: str = "auto"


@dataclass(frozen=True)
class WeatherData:
    temp_c: float
    feels_c: float
    weather_code: int
    wind_kmh: float
    is_day: bool
    today_hi_c: float | None = None
    today_lo_c: float | None = None
    tomorrow_hi_c: float | None = None
    tomorrow_lo_c: float | None = None
    tomorrow_code: int | None = None
    tomorrow_precip_pct: int | None = None


@dataclass(frozen=True)
class AlertData:
    event: str
    until_text: str
    severity: str


def fold_ascii(text: str) -> str:
    """Fold ``text`` to printable ASCII (0x20..0x7E), preserving only known ``{token}`` icons.

    Applies smart-quote / dash / ellipsis / degree (``{deg}``) / bullet (``{dot}``) mapping,
    NFKD decomposition, drops remaining non-ASCII, collapses whitespace, and drops stray
    ``{`` / ``}`` that do not form a known icon token.
    """
    if not text:
        return ""
    s = text.translate(_CHAR_MAP)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if 0x20 <= ord(ch) <= 0x7E or ch in "\t\r\n")
    s = _WHITESPACE_RE.sub(" ", s).strip()

    # Protect known {token} markers, drop all other braces, then restore.
    out: list[str] = []
    pos = 0
    for m in _TOKEN_RE.finditer(s):
        before = s[pos : m.start()].replace("{", "").replace("}", "")
        out.append(before)
        tok = m.group(1)
        if tok in KNOWN_TOKENS:
            out.append("{" + tok + "}")
        else:
            out.append(tok)
        pos = m.end()
    out.append(s[pos:].replace("{", "").replace("}", ""))
    folded = _WHITESPACE_RE.sub(" ", "".join(out)).strip()
    return folded


def trim_text(text: str, max_len: int = NEWS_MAX_CHARS) -> str:
    """Trim ASCII text to at most ``max_len`` characters at a word boundary with ``"..."``."""
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text
    if max_len <= 3:
        return text[:max_len]
    budget = max_len - 3
    cut = text[:budget]
    # Avoid cutting inside a {token}.
    last_open = cut.rfind("{")
    last_close = cut.rfind("}")
    if last_open > last_close:
        cut = cut[:last_open]
    # Prefer cutting at the last whitespace boundary when it preserves a meaningful prefix.
    sp = cut.rfind(" ")
    if sp > 0:
        cut = cut[:sp]
    cut = cut.rstrip(" ,;:-.")
    if not cut:
        cut = text[:budget].rstrip()
        last_open = cut.rfind("{")
        last_close = cut.rfind("}")
        if last_open > last_close:
            cut = cut[:last_open].rstrip()
    return f"{cut}..."


def _clean_item_text(text: str, max_len: int = ITEM_TEXT_MAX_BYTES) -> str:
    return trim_text(fold_ascii(text), max_len)


def wmo_to_icon_word(code: int | None, is_day: bool = True) -> tuple[str, str]:
    """Map a WMO weather code to ``(icon_token, short_word)``."""
    if code is None:
        return ("cloud", "Weather")
    entry = _WMO_TABLE.get(int(code))
    if entry is None:
        return ("cloud", "Unknown")
    day_icon, night_icon, word = entry
    return (day_icon if is_day else night_icon, word)


def effective_unit(units: str, country_code: str) -> str:
    """Resolve ``auto`` / ``f`` / ``c`` to ``"F"`` or ``"C"``."""
    u = str(units or "auto").strip().lower()
    if u == "f":
        return "F"
    if u == "c":
        return "C"
    return "F" if country_code.strip().upper() in FAHRENHEIT_COUNTRIES else "C"


def _fmt_temp(temp_c: float, unit: str) -> int:
    if unit == "F":
        return round(temp_c * 9.0 / 5.0 + 32.0)
    return round(temp_c)


def is_valid_http_url(url: str) -> bool:
    """True only for non-empty ``http://`` or ``https://`` URLs with a host."""
    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


def _decompress_bounded(data: bytes, encoding: str, max_bytes: int) -> bytes:
    """Decompress gzip/deflate HTTP payloads while enforcing ``max_bytes``."""
    enc = (encoding or "").strip().lower()
    if enc == "gzip" or (not enc and data[:2] == b"\x1f\x8b"):
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif enc == "deflate":
        decomp = zlib.decompressobj()
    else:
        return data
    out = decomp.decompress(data, max_bytes + 1)
    if len(out) > max_bytes:
        raise ValueError(f"response exceeds {max_bytes} byte limit")
    tail = decomp.flush(max_bytes + 1 - len(out))
    out += tail
    if len(out) > max_bytes:
        raise ValueError(f"response exceeds {max_bytes} byte limit")
    return out


def default_http_fetch(
    url: str,
    headers: dict[str, str] | None = None,
    timeout_s: float = HTTP_TIMEOUT_S,
    max_bytes: int = MAX_FEED_BYTES,
) -> bytes:
    """Streaming HTTP(S) GET capped at ``max_bytes`` bytes with ``timeout_s`` timeout."""
    if not is_valid_http_url(url):
        raise ValueError(f"unsupported URL scheme: {url!r}")
    req_headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        encoding = resp.headers.get("Content-Encoding", "") if getattr(resp, "headers", None) else ""
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(min(65536, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"response exceeds {max_bytes} byte limit")
            chunks.append(chunk)
    raw = b"".join(chunks)
    if encoding or raw[:2] == b"\x1f\x8b":
        try:
            raw = _decompress_bounded(raw, encoding, max_bytes)
        except zlib.error:
            if encoding == "deflate":
                raw = _decompress_bounded(raw, "", max_bytes)
            else:
                # Fallback to stdlib gzip if headers had odd trailers
                if encoding.strip().lower() == "gzip" or raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                    if len(raw) > max_bytes:
                        raise ValueError(f"response exceeds {max_bytes} byte limit")
                else:
                    raise
    return raw


def _fetch_json(http_fetch: FetchFunc, url: str, headers: dict[str, str] | None = None) -> Any:
    raw = http_fetch(url, headers or {}, HTTP_TIMEOUT_S, MAX_FEED_BYTES)
    return json.loads(raw.decode("utf-8"))


# --------------------------------------------------------------------------- parsers & fetchers


def _format_location_name(name: str, admin1: str, country_code: str) -> str:
    name = name.strip()
    admin1 = admin1.strip()
    cc = country_code.strip().upper()
    if admin1 and admin1.lower() != name.lower():
        return f"{name}, {admin1}"
    if cc and cc.lower() != name.lower():
        return f"{name}, {cc}"
    return name


def parse_open_meteo_geocode(data: Any, query: str) -> ResolvedLocation | None:
    if not isinstance(data, dict):
        return None
    results = data.get("results")
    if not isinstance(results, list) or not results:
        return None
    r = results[0]
    if not isinstance(r, dict):
        return None
    try:
        lat = float(r["latitude"])
        lon = float(r["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    name = str(r.get("name") or query).strip()
    admin1 = str(r.get("admin1") or "").strip()
    cc = str(r.get("country_code") or "").strip().upper()
    tz = str(r.get("timezone") or "auto").strip() or "auto"
    return ResolvedLocation(
        query=query,
        name=_format_location_name(name, admin1, cc),
        lat=lat,
        lon=lon,
        country_code=cc,
        timezone=tz,
    )


def parse_zippopotam(data: Any, zip_code: str) -> ResolvedLocation | None:
    if not isinstance(data, dict):
        return None
    places = data.get("places")
    if not isinstance(places, list) or not places:
        return None
    p = places[0]
    if not isinstance(p, dict):
        return None
    try:
        lat = float(p["latitude"])
        lon = float(p["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    city = str(p.get("place name") or zip_code).strip()
    state = str(p.get("state abbreviation") or p.get("state") or "").strip()
    display = f"{city}, {state}" if state else city
    return ResolvedLocation(
        query=zip_code,
        name=display,
        lat=lat,
        lon=lon,
        country_code="US",
        timezone="auto",
    )


def _match_geocode_hint(results: list[Any], hint: str) -> dict[str, Any] | None:
    h = hint.strip().upper()
    if not h:
        return None
    h_cc = _COUNTRY_ALIASES.get(h, h)
    hl = hint.strip().lower()
    for r in results:
        if not isinstance(r, dict):
            continue
        cc = str(r.get("country_code") or "").strip().upper()
        country = str(r.get("country") or "").strip().lower()
        admin1 = str(r.get("admin1") or "").strip().lower()
        if h_cc == cc or hl == country or hl == admin1 or (len(hl) >= 3 and (hl in admin1 or hl in country)):
            return r
    return None


def _local_country_code() -> str:
    """Best-effort 2-letter ISO country code from the host locale or timezone (e.g. ``'US'``)."""
    candidates: list[str] = []
    try:
        loc_name = locale.getlocale()[0]
        if loc_name:
            candidates.append(loc_name)
    except Exception:
        pass
    for env_key in ("LC_ALL", "LC_CTYPE", "LANG"):
        val = os.environ.get(env_key)
        if val:
            candidates.append(val)
    for raw in candidates:
        base = raw.split(".", 1)[0].split("@", 1)[0]
        if "_" in base:
            cc = base.rsplit("_", 1)[1].strip().upper()
            if len(cc) == 2 and cc.isalpha():
                return cc
    try:
        tz = os.path.realpath("/etc/localtime")
        if "/America/" in tz:
            return "US"
    except OSError:
        pass
    return ""


def _pick_postal_result(results: list[Any], prefer_cc: str) -> dict[str, Any] | None:
    if prefer_cc:
        for r in results:
            if isinstance(r, dict) and str(r.get("country_code") or "").strip().upper() == prefer_cc:
                return r
    return results[0] if results and isinstance(results[0], dict) else None


def resolve_location(
    query: str,
    http_fetch: FetchFunc = default_http_fetch,
    *,
    prefer_country: str | None = None,
) -> ResolvedLocation:
    q = str(query or "").strip()
    if not q:
        raise ValueError("location is empty")
    is_postal5 = bool(_US_ZIP_RE.match(q))
    encoded = urllib.parse.quote(q, safe="")
    count = 10 if is_postal5 else 1
    geo_url = f"https://geocoding-api.open-meteo.com/v1/search?name={encoded}&count={count}&format=json"
    data = _fetch_json(http_fetch, geo_url)
    if is_postal5 and isinstance(data, dict) and isinstance(data.get("results"), list) and data["results"]:
        pref = (prefer_country if prefer_country is not None else _local_country_code()).strip().upper()
        picked = _pick_postal_result(data["results"], pref)
        if picked is not None:
            loc = parse_open_meteo_geocode({"results": [picked]}, q)
            if loc is not None:
                return loc
    else:
        loc = parse_open_meteo_geocode(data, q)
        if loc is not None:
            return loc
    if "," in q:
        parts = [p.strip() for p in q.split(",") if p.strip()]
        if len(parts) >= 2:
            city_enc = urllib.parse.quote(parts[0], safe="")
            city_url = f"https://geocoding-api.open-meteo.com/v1/search?name={city_enc}&count=10&format=json"
            cdata = _fetch_json(http_fetch, city_url)
            results = cdata.get("results") if isinstance(cdata, dict) else None
            if isinstance(results, list) and results:
                picked = _match_geocode_hint(results, parts[1])
                if picked is None and len(parts) >= 3:
                    picked = _match_geocode_hint(results, parts[2])
                if picked is not None:
                    loc = parse_open_meteo_geocode({"results": [picked]}, q)
                    if loc is not None:
                        return loc
    if is_postal5:
        zip_url = f"https://api.zippopotam.us/us/{q}"
        zdata = _fetch_json(http_fetch, zip_url)
        loc = parse_zippopotam(zdata, q)
        if loc is not None:
            return loc
    raise ValueError(f"location not found: {q}")


def _opt_float(seq: Any, idx: int) -> float | None:
    if not isinstance(seq, list) or idx >= len(seq) or seq[idx] is None:
        return None
    try:
        return float(seq[idx])
    except (TypeError, ValueError):
        return None


def _opt_int(seq: Any, idx: int) -> int | None:
    if not isinstance(seq, list) or idx >= len(seq) or seq[idx] is None:
        return None
    try:
        return round(float(seq[idx]))
    except (TypeError, ValueError):
        return None


def parse_open_meteo_weather(data: Any) -> WeatherData:
    if not isinstance(data, dict):
        raise ValueError("invalid weather response")
    cur = data.get("current")
    if not isinstance(cur, dict):
        raise ValueError("missing current weather")
    temp_c = float(cur["temperature_2m"])
    feels_c = float(cur.get("apparent_temperature", temp_c))
    code = int(cur.get("weather_code", 0))
    wind_kmh = float(cur.get("wind_speed_10m", 0.0))
    is_day = bool(int(cur.get("is_day", 1)))

    daily = data.get("daily") if isinstance(data.get("daily"), dict) else {}
    hi_arr = daily.get("temperature_2m_max")
    lo_arr = daily.get("temperature_2m_min")
    code_arr = daily.get("weather_code")
    precip_arr = daily.get("precipitation_probability_max")

    return WeatherData(
        temp_c=temp_c,
        feels_c=feels_c,
        weather_code=code,
        wind_kmh=wind_kmh,
        is_day=is_day,
        today_hi_c=_opt_float(hi_arr, 0),
        today_lo_c=_opt_float(lo_arr, 0),
        tomorrow_hi_c=_opt_float(hi_arr, 1),
        tomorrow_lo_c=_opt_float(lo_arr, 1),
        tomorrow_code=_opt_int(code_arr, 1),
        tomorrow_precip_pct=_opt_int(precip_arr, 1),
    )


def fetch_weather(loc: ResolvedLocation, http_fetch: FetchFunc = default_http_fetch) -> WeatherData:
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={loc.lat:.4f}&longitude={loc.lon:.4f}"
        "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,is_day"
        "&daily=temperature_2m_max,temperature_2m_min,weather_code,precipitation_probability_max"
        "&timezone=auto&temperature_unit=celsius&wind_speed_unit=kmh&forecast_days=2"
    )
    data = _fetch_json(http_fetch, url)
    return parse_open_meteo_weather(data)


def _format_alert_until(raw_iso: str, tz_name: str = "auto") -> str:
    s = str(raw_iso or "").strip()
    if not s:
        return ""
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if tz_name and tz_name != "auto":
        try:
            from zoneinfo import ZoneInfo

            dt = dt.astimezone(ZoneInfo(tz_name))
        except Exception:
            pass
    hour = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    return f"{hour}:{dt.minute:02d} {ampm}"


def parse_nws_alerts(data: Any, tz_name: str = "auto") -> list[AlertData]:
    if not isinstance(data, dict):
        raise ValueError("invalid alerts response")
    features = data.get("features")
    if not isinstance(features, list):
        return []
    alerts: list[AlertData] = []
    seen: set[tuple[str, str]] = set()
    for feat in features:
        if not isinstance(feat, dict):
            continue
        props = feat.get("properties")
        if not isinstance(props, dict):
            continue
        event = str(props.get("event") or "").strip()
        if not event:
            continue
        severity = str(props.get("severity") or "").strip()
        keep = severity in ("Severe", "Extreme") or (
            severity == "Moderate" and "warning" in event.lower()
        )
        if not keep:
            continue
        until_raw = str(props.get("ends") or props.get("expires") or "")
        until_text = _format_alert_until(until_raw, tz_name)
        key = (event.lower(), until_text)
        if key in seen:
            continue
        seen.add(key)
        alerts.append(AlertData(event=event, until_text=until_text, severity=severity))
    return alerts


def fetch_alerts(loc: ResolvedLocation, http_fetch: FetchFunc = default_http_fetch) -> list[AlertData]:
    if loc.country_code.upper() != "US":
        return []
    url = f"https://api.weather.gov/alerts/active?point={loc.lat:.4f},{loc.lon:.4f}"
    headers = {
        "User-Agent": NWS_USER_AGENT,
        "Accept": "application/geo+json",
    }
    data = _fetch_json(http_fetch, url, headers=headers)
    return parse_nws_alerts(data, tz_name=loc.timezone)


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[-1].lower()
    return tag.lower()


def _clean_headline(raw: str) -> str:
    # Strip any inline HTML tags and unescape entities before ASCII folding.
    text = _HTML_TAG_RE.sub("", str(raw or ""))
    text = html.unescape(text)
    return fold_ascii(text)


def _elem_text(elem: ET.Element) -> str:
    return "".join(elem.itertext()).strip()


def _strip_xml_preamble(raw_xml: bytes) -> bytes:
    data = raw_xml
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.lstrip()


def _discover_feed_url(raw_html: bytes, base_url: str) -> str | None:
    """Find an RSS/Atom ``<link rel="alternate">`` URL inside an HTML page."""
    head = raw_html[:65536]
    for m in _LINK_TAG_RE.finditer(head):
        attrs: dict[str, str] = {}
        for am in _ATTR_RE.finditer(m.group(0)):
            key = am.group(1).decode("ascii", "ignore").lower()
            val_b = am.group(2) if am.group(2) is not None else (am.group(3) if am.group(3) is not None else am.group(4))
            attrs[key] = html.unescape((val_b or b"").decode("utf-8", "ignore")).strip()
        rel = attrs.get("rel", "").lower().split()
        ftype = attrs.get("type", "").lower().split(";", 1)[0].strip()
        href = attrs.get("href", "")
        if "alternate" in rel and ftype in ("application/rss+xml", "application/atom+xml", "application/xml", "text/xml") and href:
            resolved = urllib.parse.urljoin(base_url, href)
            if is_valid_http_url(resolved):
                return resolved
    return None


def parse_rss_or_atom(
    raw_xml: bytes,
    *,
    prefix: str = "",
    max_items: int = NEWS_MAX_ITEMS,
    max_chars: int = NEWS_MAX_CHARS,
) -> list[str]:
    """Parse RSS 2.0 or Atom XML safely and return folded, deduped, trimmed headlines."""
    if not raw_xml:
        raise ValueError("empty feed")
    if len(raw_xml) > MAX_FEED_BYTES:
        raise ValueError(f"feed exceeds {MAX_FEED_BYTES} bytes")
    if _UNSAFE_XML_RE.search(raw_xml):
        raise ValueError("feed rejected: DOCTYPE/ENTITY declarations are not allowed")

    cleaned = _strip_xml_preamble(raw_xml)
    if not cleaned:
        raise ValueError("empty feed")
    root = ET.fromstring(cleaned)
    titles: list[str] = []
    root_tag = _local_tag(root.tag)

    if root_tag == "rss" or root_tag == "rdf":
        for elem in root.iter():
            if _local_tag(elem.tag) == "item":
                for child in elem:
                    if _local_tag(child.tag) == "title":
                        txt = _elem_text(child)
                        if txt:
                            titles.append(txt)
                            break
    elif root_tag == "feed":
        for child in root:
            if _local_tag(child.tag) == "entry":
                for sub in child:
                    if _local_tag(sub.tag) == "title":
                        txt = _elem_text(sub)
                        if txt:
                            titles.append(txt)
                            break
    else:
        raise ValueError(f"unsupported feed format: {root_tag}")

    return _finalize_headlines(titles, prefix=prefix, max_items=max_items, max_chars=max_chars)


def _finalize_headlines(
    raw_titles: list[str],
    *,
    prefix: str = "",
    max_items: int = NEWS_MAX_ITEMS,
    max_chars: int = NEWS_MAX_CHARS,
) -> list[str]:
    pfx = fold_ascii(prefix).strip()
    if pfx and not pfx.endswith(":"):
        pfx = f"{pfx}:"
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_titles:
        title = _clean_headline(raw)
        if not title:
            continue
        dedupe_key = title.lower()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        # "New York: New York governor ..." -> the headline already names the source/place: no prefix
        named = pfx and title.lower().startswith(pfx[:-1].lower() + " ")
        full = f"{pfx} {title}" if pfx and not named else title
        out.append(trim_text(full, max_chars))
        if len(out) >= max_items:
            break
    return out


def fetch_hn_headlines(
    http_fetch: FetchFunc = default_http_fetch,
    *,
    max_items: int = NEWS_MAX_ITEMS,
    max_chars: int = NEWS_MAX_CHARS,
) -> list[str]:
    ids = _fetch_json(http_fetch, HN_TOPSTORIES_URL)
    if not isinstance(ids, list):
        raise ValueError("invalid HN topstories response")
    raw_titles: list[str] = []
    for story_id in ids[: max_items * 2]:
        if len(raw_titles) >= max_items * 2:
            break
        if not isinstance(story_id, int):
            continue
        try:
            item = _fetch_json(http_fetch, HN_ITEM_URL.format(id=story_id))
        except Exception:
            continue
        if not isinstance(item, dict) or item.get("deleted") or item.get("dead"):
            continue
        title = item.get("title")
        if isinstance(title, str) and title.strip():
            raw_titles.append(title)
            if len(raw_titles) >= max_items:
                break
    return _finalize_headlines(raw_titles, prefix="HN:", max_items=max_items, max_chars=max_chars)


def split_feed_urls(feed_url: str) -> list[str]:
    """The Feed URL field -> up to MAX_CUSTOM_FEEDS distinct URLs (space or ``|`` separated)."""
    out: list[str] = []
    for u in _FEED_SPLIT_RE.split(str(feed_url or "").strip()):
        u = u.strip("<>\"',;")
        if u.lower().startswith("feed://"):
            u = "https://" + u[7:]
        if u and u not in out:
            out.append(u)
    return out[:MAX_CUSTOM_FEEDS]


def feed_label(raw_xml: bytes, url: str) -> str:
    """Short source label for a custom feed: its channel/feed title, else the site name from the URL."""
    title = ""
    try:
        root = ET.fromstring(_strip_xml_preamble(raw_xml))
        node = root.find("channel") if _local_tag(root.tag) in ("rss", "rdf") else root
        if node is None:  # RSS 1.0 (rdf) keeps channel in a namespace
            node = next((e for e in root if _local_tag(e.tag) == "channel"), root)
        for child in node:
            if _local_tag(child.tag) == "title":
                txt = _elem_text(child)
                if txt:
                    title = _clean_headline(txt)
                    break
    except ET.ParseError:
        pass
    if title:
        # "Site - All Posts" / "All Top News -- ScienceDaily" -> the part naming the site (matched against the
        # URL's host), else the first part
        host_key = (urllib.parse.urlsplit(url).hostname or "").replace(".", "").lower()
        for sep in (" -- ", " - ", " | ", ": "):
            if sep in title:
                parts = [p.strip() for p in title.split(sep) if p.strip()]
                match = [p for p in parts if p.replace(" ", "").lower() in host_key]
                title = (match or parts or [title])[0]
                break
    if not title:
        host = urllib.parse.urlsplit(url).hostname or ""
        labels = [p for p in host.split(".") if p not in ("www", "feeds", "feed", "rss", "m")]
        title = labels[-2] if len(labels) >= 2 else (labels[0] if labels else "")
        title = title[:1].upper() + title[1:]
    if len(title) > FEED_LABEL_MAX:
        title = title[:FEED_LABEL_MAX].rstrip()
    return title


def _interleave(lists: list[list[str]], cap: int) -> list[str]:
    out: list[str] = []
    for i in range(max((len(x) for x in lists), default=0)):
        for x in lists:
            if i < len(x):
                out.append(x[i])
                if len(out) >= cap:
                    return out
    return out


def fetch_news(
    source: str,
    feed_url: str = "",
    http_fetch: FetchFunc = default_http_fetch,
    *,
    place: str = "",
) -> list[str]:
    """Headlines for a news source. ``custom`` takes up to 4 URLs (headlines alternate between feeds; one
    failing feed doesn't hide the others); ``local`` searches Google News for ``place``."""
    src = str(source or "off").strip().lower()
    if src == "off":
        return []
    if src == "hn":
        return fetch_hn_headlines(http_fetch)
    if src == "custom":
        urls = split_feed_urls(feed_url)
        if not urls:
            raise ValueError("enter a feed URL")
        bad = [u for u in urls if not is_valid_http_url(u)]
        if bad:
            raise ValueError("custom feed URL must start with http:// or https://")
        per_feed: list[list[str]] = []
        errors: list[str] = []
        for url in urls:
            try:
                raw = http_fetch(url, {}, HTTP_TIMEOUT_S, MAX_FEED_BYTES)
                try:
                    label = feed_label(raw, url) if len(urls) > 1 else ""
                    per_feed.append(parse_rss_or_atom(raw, prefix=label))
                except (ET.ParseError, ValueError) as parse_err:
                    # If the user pasted a website URL instead of its RSS XML, follow <link rel="alternate">.
                    alt_url = _discover_feed_url(raw, url)
                    if alt_url and alt_url != url:
                        raw2 = http_fetch(alt_url, {}, HTTP_TIMEOUT_S, MAX_FEED_BYTES)
                        label2 = feed_label(raw2, alt_url) if len(urls) > 1 else ""
                        per_feed.append(parse_rss_or_atom(raw2, prefix=label2))
                    else:
                        raise parse_err
            except Exception as e:
                errors.append(f"{urllib.parse.urlsplit(url).hostname or url}: {e}")
        if not per_feed:
            raise ValueError("; ".join(errors))
        if errors:
            logger.info("Marquee news: %d of %d custom feeds failed: %s", len(errors), len(urls), "; ".join(errors))
        return _interleave(per_feed, NEWS_MAX_TOTAL if len(urls) > 1 else NEWS_MAX_ITEMS)
    if src == "local":
        parts = [p.strip() for p in str(place or "").split(",") if p.strip()]
        if not parts:
            raise ValueError("local news needs a location")
        q = parts[0]
        # "Springfield, IL, US" -> '"Springfield" IL': the region keeps same-named towns elsewhere out
        search = f'"{q}" {parts[1]}' if len(parts) > 1 else f'"{q}"'
        url = LOCAL_NEWS_URL.format(q=urllib.parse.quote_plus(search))
        raw = http_fetch(url, {}, HTTP_TIMEOUT_S, MAX_FEED_BYTES)
        return parse_rss_or_atom(raw, prefix=f"{fold_ascii(q)}:")
    if src in NEWS_FEEDS:
        label, url = NEWS_FEEDS[src]
        raw = http_fetch(url, {}, HTTP_TIMEOUT_S, MAX_FEED_BYTES)
        return parse_rss_or_atom(raw, prefix=f"{label}:")
    raise ValueError(f"unknown news source: {src}")


# --------------------------------------------------------------------------- item builder


def build_weather_items(
    weather: WeatherData,
    unit: str,
    *,
    ttl_s: int = WEATHER_TTL_S,
) -> list[MarqueeItem]:
    """Build ``s``, ``w``, and (if tomorrow is available) ``f`` wire items."""
    u = "F" if str(unit).upper() == "F" else "C"
    temp = _fmt_temp(weather.temp_c, u)
    feels = _fmt_temp(weather.feels_c, u)
    icon, word = wmo_to_icon_word(weather.weather_code, weather.is_day)

    s_parts = [f"icon={icon}", f"temp={temp}", f"unit={u}"]
    if weather.today_hi_c is not None:
        s_parts.append(f"hi={_fmt_temp(weather.today_hi_c, u)}")
    if weather.today_lo_c is not None:
        s_parts.append(f"lo={_fmt_temp(weather.today_lo_c, u)}")
    items: list[MarqueeItem] = [
        MarqueeItem(kind="s", prio=0, ttl_s=ttl_s, text=_clean_item_text(" ".join(s_parts))),
        MarqueeItem(
            kind="w",
            prio=0,
            ttl_s=ttl_s,
            text=_clean_item_text(f"{{{icon}}} {temp}{{deg}}{u} {word}, feels {feels}{{deg}}"),
        ),
    ]

    if weather.tomorrow_hi_c is not None and weather.tomorrow_lo_c is not None:
        t_hi = _fmt_temp(weather.tomorrow_hi_c, u)
        t_lo = _fmt_temp(weather.tomorrow_lo_c, u)
        t_icon, t_word = wmo_to_icon_word(weather.tomorrow_code, True)
        if weather.tomorrow_precip_pct is not None and weather.tomorrow_precip_pct > 0:
            f_text = f"Tomorrow {{{t_icon}}} {t_hi}{{deg}}/{t_lo}{{deg}} {weather.tomorrow_precip_pct}% rain"
        else:
            f_text = f"Tomorrow {{{t_icon}}} {t_hi}{{deg}}/{t_lo}{{deg}} {t_word}"
        items.append(MarqueeItem(kind="f", prio=0, ttl_s=ttl_s, text=_clean_item_text(f_text)))
    return items


def build_alert_items(alerts: list[AlertData], *, ttl_s: int = ALERT_TTL_S) -> list[MarqueeItem]:
    items: list[MarqueeItem] = []
    for a in alerts:
        text = f"{{warn}} {a.event} until {a.until_text}" if a.until_text else f"{{warn}} {a.event}"
        items.append(MarqueeItem(kind="a", prio=9, ttl_s=ttl_s, text=_clean_item_text(text)))
    return items


def build_news_items(headlines: list[str], *, ttl_s: int = NEWS_TTL_S) -> list[MarqueeItem]:
    return [
        MarqueeItem(kind="n", prio=0, ttl_s=ttl_s, text=_clean_item_text(h))
        for h in headlines[:NEWS_MAX_TOTAL]
        if h
    ]


# --------------------------------------------------------------------------- manager


def _norm_bool(v: Any, default: bool) -> bool:
    return bool(v) if isinstance(v, bool) else default


def _norm_str(v: Any, default: str = "") -> str:
    return v.strip() if isinstance(v, str) else default


class MarqueeFeedManager:
    """Caches geocoding, weather, NWS alerts, and news feeds with refresh timers and staleness drops."""

    def __init__(
        self,
        *,
        http_fetch: FetchFunc = default_http_fetch,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http_fetch = http_fetch
        self._clock = clock
        self._lock = threading.Lock()

        self._last_active_at: float | None = None
        self._loc_cache: dict[str, ResolvedLocation] = {}

        # Weather & alerts state (tied to _weather_query).
        self._weather_query: str = ""
        self._location: ResolvedLocation | None = None
        self._loc_error: str = ""
        self._loc_attempt_at: float | None = None

        self._weather: WeatherData | None = None
        self._weather_at: float | None = None
        self._weather_attempt_at: float | None = None
        self._weather_error: str = ""

        self._alerts: list[AlertData] = []
        self._alerts_at: float | None = None
        self._alerts_attempt_at: float | None = None
        self._alerts_error: str = ""

        # News state (tied to _news_sig).
        self._news_sig: tuple[str, str] = ("off", "")
        self._news: list[str] = []
        self._news_at: float | None = None
        self._news_attempt_at: float | None = None
        self._news_error: str = ""

        # Log-once state tracking per feed.
        self._logged_state: dict[str, str] = {}

    def _log_state(self, feed: str, state: str, message: str, *, is_error: bool = False) -> None:
        prev = self._logged_state.get(feed)
        if prev == state:
            return
        self._logged_state[feed] = state
        if is_error:
            logger.warning("Marquee %s feed error: %s", feed, message)
        else:
            logger.info("Marquee %s feed: %s", feed, message)

    def _is_within_fetch_window(self, active: bool, now: float) -> bool:
        if active:
            self._last_active_at = now
            return True
        if self._last_active_at is None:
            return False
        return (now - self._last_active_at) <= ACTIVE_GRACE_S

    def _sync_param_keys(self, location_q: str, news_src: str, feed_url: str) -> None:
        if location_q != self._weather_query:
            self._weather_query = location_q
            self._location = self._loc_cache.get(location_q.lower())
            self._loc_error = ""
            self._loc_attempt_at = None
            self._weather = None
            self._weather_at = None
            self._weather_attempt_at = None
            self._weather_error = ""
            self._alerts = []
            self._alerts_at = None
            self._alerts_attempt_at = None
            self._alerts_error = ""

        new_sig = self._news_key(news_src, feed_url, location_q)
        if new_sig != self._news_sig:
            self._news_sig = new_sig
            self._news = []
            self._news_at = None
            self._news_attempt_at = None
            self._news_error = ""

    @staticmethod
    def _news_key(news_src: str, feed_url: str, location_q: str) -> tuple[str, str]:
        if news_src == "custom":
            return (news_src, feed_url)
        if news_src == "local":
            return (news_src, location_q.lower())
        return (news_src, "")

    def refresh(self, params: dict[str, Any], *, active: bool, now: float | None = None) -> bool:
        """Fetch any due feeds (call in a worker thread). Returns True if items may have changed."""
        t = self._clock() if now is None else float(now)
        weather_on = _norm_bool(params.get("weather"), True)
        location_q = _norm_str(params.get("location"))
        news_src = _norm_str(params.get("news"), "off").lower() or "off"
        feed_url = _norm_str(params.get("feed_url"))

        with self._lock:
            self._sync_param_keys(location_q, news_src, feed_url)
            if not self._is_within_fetch_window(active, t):
                return False

            need_loc = (
                weather_on
                and bool(location_q)
                and self._location is None
                and self._due(self._loc_attempt_at, None, WEATHER_REFRESH_S, t)
            )
            loc = self._location
            need_weather = (
                weather_on
                and loc is not None
                and self._due(self._weather_attempt_at, self._weather_at, WEATHER_REFRESH_S, t)
            )
            need_alerts = (
                weather_on
                and loc is not None
                and loc.country_code.upper() == "US"
                and self._due(self._alerts_attempt_at, self._alerts_at, ALERTS_REFRESH_S, t)
            )
            need_news = (
                news_src != "off"
                and self._due(self._news_attempt_at, self._news_at, NEWS_REFRESH_S, t)
            )

        changed = False

        if need_loc:
            try:
                resolved = resolve_location(location_q, self._http_fetch)
            except Exception as e:
                err = str(e)
                with self._lock:
                    if self._weather_query == location_q:
                        self._loc_attempt_at = t
                        self._loc_error = err
                self._log_state("location", f"err:{err}", err, is_error=True)
            else:
                with self._lock:
                    self._loc_cache[location_q.lower()] = resolved
                    if self._weather_query == location_q:
                        self._location = resolved
                        self._loc_attempt_at = t
                        self._loc_error = ""
                        loc = resolved
                        need_weather = True
                        need_alerts = resolved.country_code.upper() == "US"
                self._log_state("location", f"ok:{resolved.name}", f"resolved {resolved.name}")

        if need_weather and loc is not None:
            try:
                wdata = fetch_weather(loc, self._http_fetch)
            except Exception as e:
                err = str(e)
                with self._lock:
                    if self._location == loc:
                        self._weather_attempt_at = t
                        self._weather_error = err
                self._log_state("weather", f"err:{err}", err, is_error=True)
            else:
                with self._lock:
                    if self._location == loc:
                        self._weather = wdata
                        self._weather_at = t
                        self._weather_attempt_at = t
                        self._weather_error = ""
                        changed = True
                self._log_state("weather", "ok", f"updated for {loc.name}")

        if need_alerts and loc is not None:
            try:
                adata = fetch_alerts(loc, self._http_fetch)
            except Exception as e:
                err = str(e)
                with self._lock:
                    if self._location == loc:
                        self._alerts_attempt_at = t
                        self._alerts_error = err
                self._log_state("alerts", f"err:{err}", err, is_error=True)
            else:
                with self._lock:
                    if self._location == loc:
                        if adata != self._alerts:
                            changed = True
                        self._alerts = adata
                        self._alerts_at = t
                        self._alerts_attempt_at = t
                        self._alerts_error = ""
                self._log_state("alerts", "ok", f"{len(adata)} active alert(s)")

        if need_news and news_src == "local" and loc is None:
            # Local news searches by the weather location's place name: wait for it to resolve
            # (a location is needed even with weather off).
            need_news = False
            if location_q and self._location is None and self._due(self._loc_attempt_at, None, WEATHER_REFRESH_S, t):
                try:
                    loc = resolve_location(location_q, self._http_fetch)
                    with self._lock:
                        self._loc_cache[location_q.lower()] = loc
                        if self._weather_query == location_q:
                            self._location = loc
                            self._loc_attempt_at = t
                            self._loc_error = ""
                    need_news = True
                except Exception as e:
                    err = str(e)
                    with self._lock:
                        self._loc_attempt_at = t
                        self._loc_error = err
                        self._news_attempt_at = t
                        self._news_error = err
            elif not location_q:
                with self._lock:
                    self._news_error = "local news needs a location"
            else:
                with self._lock:
                    if self._loc_error:
                        self._news_error = self._loc_error

        if need_news:
            sig = self._news_key(news_src, feed_url, location_q)
            try:
                headlines = fetch_news(news_src, feed_url, self._http_fetch,
                                       place=loc.name if loc is not None else "")
            except Exception as e:
                err = str(e)
                with self._lock:
                    if self._news_sig == sig:
                        self._news_attempt_at = t
                        self._news_error = err
                self._log_state("news", f"err:{err}", err, is_error=True)
            else:
                with self._lock:
                    if self._news_sig == sig:
                        if headlines != self._news:
                            changed = True
                        self._news = headlines
                        self._news_at = t
                        self._news_attempt_at = t
                        self._news_error = ""
                self._log_state("news", f"ok:{news_src}", f"{len(headlines)} headline(s) from {news_src}")

        return changed

    @staticmethod
    def _due(last_attempt: float | None, last_ok: float | None, interval_s: float, now: float) -> bool:
        if last_ok is not None and (now - last_ok) < interval_s:
            return False
        if last_attempt is not None and (now - last_attempt) < ERROR_RETRY_S:
            return False
        return True

    def get_items(self, params: dict[str, Any], now: float | None = None) -> list[MarqueeItem]:
        """Build the current non-stale wire item set (max 32 items)."""
        t = self._clock() if now is None else float(now)
        weather_on = _norm_bool(params.get("weather"), True)
        units = _norm_str(params.get("units"), "auto")
        news_src = _norm_str(params.get("news"), "off").lower() or "off"
        location_q = _norm_str(params.get("location"))
        feed_url = _norm_str(params.get("feed_url"))

        with self._lock:
            self._sync_param_keys(location_q, news_src, feed_url)
            items: list[MarqueeItem] = []

            if weather_on and self._location is not None:
                unit = effective_unit(units, self._location.country_code)
                if self._weather is not None and self._weather_at is not None:
                    if (t - self._weather_at) <= WEATHER_MAX_AGE_S:
                        items.extend(build_weather_items(self._weather, unit))
                if (
                    self._location.country_code.upper() == "US"
                    and self._alerts
                    and self._alerts_at is not None
                    and (t - self._alerts_at) <= ALERTS_MAX_AGE_S
                ):
                    items.extend(build_alert_items(self._alerts))

            if news_src != "off" and self._news and self._news_at is not None:
                if (t - self._news_at) <= NEWS_MAX_AGE_S:
                    items.extend(build_news_items(self._news))

        return items[:MAX_WIRE_ITEMS]

    def get_status(self, params: dict[str, Any], now: float | None = None) -> dict[str, Any]:
        """Return per-feed status (ok/error/age, resolved place name) for the local status API."""
        t = self._clock() if now is None else float(now)
        weather_on = _norm_bool(params.get("weather"), True)
        location_q = _norm_str(params.get("location"))
        news_src = _norm_str(params.get("news"), "off").lower() or "off"
        feed_url = _norm_str(params.get("feed_url"))

        with self._lock:
            self._sync_param_keys(location_q, news_src, feed_url)
            w_age = int(max(0.0, t - self._weather_at)) if self._weather_at is not None else None
            w_stale = bool(w_age is not None and w_age > WEATHER_MAX_AGE_S)
            if not weather_on:
                w_status = "off"
            elif not location_q:
                w_status = "no_location"
            elif self._loc_error and self._location is None:
                w_status = "error"
            elif self._weather is not None and not w_stale and not self._weather_error:
                w_status = "ok"
            elif self._weather_error:
                w_status = "error"
            else:
                w_status = "idle"

            a_age = int(max(0.0, t - self._alerts_at)) if self._alerts_at is not None else None
            if not weather_on or not location_q:
                a_status = "off"
            elif self._location is not None and self._location.country_code.upper() != "US":
                a_status = "not_us"
            elif self._alerts_error:
                a_status = "error"
            elif self._alerts_at is not None:
                a_status = "ok"
            else:
                a_status = "idle"

            n_age = int(max(0.0, t - self._news_at)) if self._news_at is not None else None
            n_stale = bool(n_age is not None and n_age > NEWS_MAX_AGE_S)
            if news_src == "off":
                n_status = "off"
            elif self._news_error:
                n_status = "error"
            elif self._news_at is not None and not n_stale:
                n_status = "ok"
            else:
                n_status = "idle"

            return {
                "weather": {
                    "enabled": weather_on,
                    "status": w_status,
                    "place": self._location.name if self._location is not None else "",
                    "country_code": self._location.country_code if self._location is not None else "",
                    "age_s": w_age,
                    "stale": w_stale,
                    "error": self._loc_error or self._weather_error,
                },
                "alerts": {
                    "status": a_status,
                    "count": len(self._alerts) if (a_age is not None and a_age <= ALERTS_MAX_AGE_S) else 0,
                    "age_s": a_age,
                    "error": self._alerts_error,
                },
                "news": {
                    "enabled": news_src != "off",
                    "source": news_src,
                    "status": n_status,
                    "count": len(self._news) if (n_age is not None and not n_stale) else 0,
                    "age_s": n_age,
                    "stale": n_stale,
                    "error": self._news_error,
                },
            }


def compute_set_id(items: list[MarqueeItem]) -> int:
    """Stable 16-bit hash of the item set content in ``1..65535``."""
    h = hashlib.blake2b(digest_size=2)
    for it in items:
        h.update(f"{it.kind} {it.prio} {it.ttl_s} {it.text}\n".encode("ascii", errors="ignore"))
    val = int.from_bytes(h.digest(), "big")
    return val if val != 0 else 1
