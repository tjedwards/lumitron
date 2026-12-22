# Marquee scene: design (v2, after review)

A scrolling-text scene for the Lumitron panel: custom messages plus live information (time, local weather by
ZIP/postal code, severe-weather alerts, news headlines). Goal: the best-looking, most readable text a 21x32 LED
panel can show, with creative motion and themes, and settings an ordinary user can understand.

## 0. Constraints

- Panel: 21 cols x 32 rows (production), 21x31 (default profile), 11x16 (original). Portrait. `ctx.fb` is sRGB
  bytes, row-major, **y = 0 at the bottom**. Output applies gamma LUT + power limiter.
- ESP32-S3 MicroPython, ~25-50 FPS budget, small heap. Viper only in the proven pattern (<=4 args, self-test,
  Python fallback); pure Python with precomputed tables is fast enough for 672 px.
- Panels may run without the PC (gift units). Anything that needs the internet comes from the PC; the scene must
  still be good standalone (custom text, time, date).
- Wire rules: `protocol/PROTOCOL.md` (additive under proto 1, fixtures, scene-owned UDP ports).
- Scene options schema today: `choice`, `number`, `bool`, `color`. Host UI renders each by `type`; unknown types
  render nothing (so a new type is additive).

## 1. Architecture

```
PC (host)                                        panel (firmware)
 marquee_feeds.py  weather / alerts / news         demo_marquee.py   (scene, run(ctx))
   fetch on timers, cache last-good, ASCII-fold      lumitron_glyphs.py (pixel fonts + icons)
 marquee_link.py   UDP 5011 sender  ----------->    lumitron_marquee_link.py (receiver, set assembly)
   active only while `marquee` is the scene
```

- The host reads the scene's params from its own `lumitron.json` (`scenes.marquee.params`): ZIP, units, news
  source, which feeds are on. One place to configure, in the scene inspector.
- New option type **`text`**: `{"key", "label", "type": "text", "default": "", "max_len": N, "placeholder"?}`.
  Firmware validates string + length; host UI renders a single-line TextField (commit on Enter / focus loss).

## 2. Content model

Item = `(kind, prio, text)`. Kinds: `custom`, `clock`, `date`, `weather`, `alert`, `news`. Inline tokens in text
render as icon glyphs: `{sun} {moon} {cloud} {pcloud} {rain} {snow} {storm} {fog} {wind} {deg} {up} {down}
{warn} {news} {heart} {star} {note} {dot} {tree} {gift} {bell} {snowman} {smile} {fire} {check}`. Users can type
them in custom messages too, or paste emoji: the panel draws a known emoji as the nearest icon.

Playlist (rebuilt when inputs change, at item boundaries only):
1. Active alerts first (and again every ~3 items while active), red/amber, `{warn}` prefix.
2. Then a cycle: custom messages (split on `|`), time, weather now, news headlines (N at a time),
   date, weather forecast, more news... Interleave so the clock appears every ~4 items when enabled.
3. Standalone (no PC data): custom messages + time + date; if nothing at all, "LUMITRON".

Time/date are formatted on the panel (RTC, `lumitron_time`), 12h/24h option.

## 3. Rendering

Pipeline per item: text -> **strip** (bytearray coverage 0/255, width = text px, height = font h), built once.
Per frame, a mapper samples the strip into a **virtual canvas** (VW x VH = cols x rows, or rows x cols when
rotated), then the canvas is copied to `ctx.fb` through a precomputed index map (rotation/flip).

Sampling: for canvas column x: `u = scroll + umap[x]` (q8 fixed point), `vo = voff[x]`, `shade = shade[x]`.
For each strip row r: canvas y = `base - r + vo`. Coverage = lerp(strip[u], strip[u+1], frac(u)).
All motion styles are just different (umap, voff, shade) tables:

| style | how |
|---|---|
| **Ticker** (default) | horizontal, right-to-left, umap[x] = x |
| **Stacked** | vertical sign: letters stacked top-to-bottom, scrolling up (like a vertical "HOTEL" sign); big font, readable upright on a portrait panel |
| **Credits** | word-wrapped lines rolling upward, hold when a page fits |
| **Cylinder** | text on a rotating drum: umap[x] = R*asin((x-cx)/R), shade = cos(theta) (edges darker, compressed) |
| **Wave** | voff[x] = A*sin(k*(u) + phase), baseline ripples like a flag |
| **Diagonal** | voff[x] = slope*x (sheared baseline), scroll along it; optional "barber pole" (repeat lanes) |
| **Split-flap** | pages that fit (<= N chars) flip in letter by letter with a roll animation; no scrolling |

Orientation: `upright` (default, portrait reading), `left` / `right` (text runs along the 32-px axis for panels
mounted on their side, or to read with a head tilt; gives 32 px of run and up to 21 px tall glyphs).

Layout:
- `full`: one lane, vertically centered, biggest font that fits the mode.
- `dashboard` (upright only): small static clock on top, weather icon + temperature in the middle, ticker below.
- `dual`: two lanes (e.g. news top, weather/time bottom) at slightly different speeds.

### Smoothness and readability (quality bar)

- Position is a function of time (`ctx.now_ms()`), never of frame count, so speed is steady under frame jitter.
- **Smooth mode** (default on): sub-pixel scrolling. Coverage is blended in *linear light* (coverage table maps
  0..255 linear coverage -> sRGB scale), so a glyph does not dim/pulse at half-pixel offsets.
- **Crisp mode**: integer steps only, but the step cadence is quantized to the frame rate (1 px every N frames),
  so no judder from uneven steps.
- Items that fit the window are **centered and held** (hold time option) instead of scrolling past.
- Lead-in/out: an item scrolls in from the edge and fully out before the next one; a separator glyph between
  items in ticker mode (continuous ticker option).
- Proportional fonts (glyph width trimmed), 1 px letter gap, 3 px word gap; numbers tabular in clock items.
- Text color contrast: background effects are kept dim (<= 15% of text) and get a 1-px dark "keep-out" halo
  around glyphs when a background is on.
- Frame rate 40 FPS (FRAME_MS 25) when scrolling; drop to 10 FPS while holding a static page.
- Low current by design (text on black): max_brightness ~0.14.

### Fonts (`lumitron_glyphs.py`)

Column-encoded bitmaps (one int per column, bit 0 = top row), proportional widths, full printable ASCII:

| name | size | use |
|---|---|---|
| `tiny` | 3x5 (caps only, lowercase mapped to caps) | dashboard, dual lanes, 11x16 panels |
| `classic` | 5x7 with lowercase descenders (5x8 cell) | default ticker |
| `bold` | 6x7 double-stroke verticals | far-away readability |
| `tall` | 5x11 condensed | ticker with tall letters |
| `big` | 8x14 / 10x16 | rotated orientation and stacked mode |

Plus icons for each token at 5 px, 7 px and 11 px heights.

### Themes

Palette = text color function f(item kind, strip u, time) + background + accent (separators, icons):

- **Amber LED** (classic warm amber, dim "unlit LED" dot grid behind)
- **Broadway** (warm white text, chasing bulb border around the panel edge)
- **Neon** (hot pink / cyan per item, glow halo, occasional flicker on lead-in)
- **Matrix** (green, faint falling-code background)
- **Ice** (white-cyan gradient)
- **Sunset** (vertical gradient across glyph rows: gold -> coral -> magenta)
- **Rainbow** (hue cycles along the text, slowly drifting)
- **Vaporwave** (pink/purple/cyan horizontal gradient, scanlines)
- **Custom** (color option + optional second color for a gradient)
- Kind colors stay semantic in every theme: alerts red/amber, weather uses the theme accent.

Background choice: `none`, `dots` (unlit-LED grid), `stars`, `bulbs` (border), `scanlines`.

## R. Review decisions (v2) -- these override sections 3-6 where they differ

- Sub-pixel blending in gamma ~1.6 space (`BLEND_GAMMA_LIGHT` idea from firmware/README / tests/test_subpixel.py),
  not linear 2.2 (blooms and closes counters). `ctx.out.hue_guard = True` (as demo_wordmark). max_brightness 0.18.
- FRAME_MS = 33 (30 FPS) while moving, 100 ms while a static page holds. Crisp mode speeds quantized to
  1 px per 1/2/3/4/... frames.
- No full-item strip bitmaps: an item becomes an `array("H")` of **column masks** (bit r = glyph row r from the top,
  up to 16 rows) in ONE preallocated buffer (max 2048 columns) reused for every item; zero heap churn.
- Word gap 3 px (classic) / 2 px (tiny); letter gap 1 px.
- Styles (final): `ticker` (default), `cards` (word-wrapped pages that hold, then slide up), `departure`
  (multi-line split-flap board: wrapped lines flip in char by char), `stacked` (vertical sign, letters top->bottom,
  scrolls up), `drum` (cylinder: gentle curvature + edge vignette upright, deeper when rotated), `wave`,
  `diagonal` (upright, unsheared glyphs travel along a diagonal path bottom-right -> top-left: each glyph's
  vertical offset = slope x its current screen x, stepped per glyph, never per column). `dual` layout is cut.
- Layout: `dashboard` bool (upright only): 3x5 clock on top, weather icon + temperature (from the structured `s`
  item) in the middle, ticker at the bottom; falls back to clock + ticker without weather.
- Fonts: `tiny` 3x5, `classic` 5x7 (+descenders, 8-row cell), `bold` 6x7, `tall` 5x11 (condensed), `big` =
  classic scaled 2x at build time (no extra table). Packed `bytes` tables, proportional widths.
- Themes include their background (no separate background option): amber (+dots), broadway (+chasing bulbs,
  HDR glints), neon (+glow), matrix (+rain), ice, sunset, rainbow, vaporwave (+scanlines), custom (color).
- `HIDE_OVERLAYS = ("clock",)` when the scene shows time (show_time or dashboard). If the module constant must be
  static, set it statically: the marquee owns time display.
- Params can change live (coordinator mutates ctx.params): snapshot params at item boundaries and rebuild.
- Never show errors on the LEDs; the host UI shows feed status instead.
- Pure Python (no viper) unless measurement on the board says otherwise.

## 4. Options (scenes.py, final)

New catalogue fields (additive, PROTOCOL.md section 5): option `type: "text"` (`max_len`, `placeholder`);
`show_if` may also be an object `{key: value | [values]}` (shown while that option equals one of the values;
old hosts hide such options, which is acceptable); optional `group` string (inspector draws a sub-header when the
group changes).

| group | key | label | type | values / range | default |
|---|---|---|---|---|---|
| Content | message | Message | text (200) | `|` separates messages, `{tokens}` allowed | "Hello from Lumitron {heart}" |
| Content | show_time | Time & date | bool | | true |
| Content | clock_24h | 24-hour time | bool | show_if show_time | false |
| Live info | weather | Weather | bool | needs the PC + location | true |
| Live info | location | Location | text (40) | "ZIP, postcode or city"; show_if weather | "" |
| Live info | units | Units | choice | auto, f, c; show_if weather | auto |
| Live info | news | News | choice | off, bbc, npr, guardian, ars, hn, custom | off |
| Live info | feed_url | Feed URL | text (200) | RSS/Atom; show_if {news: custom} | "" |
| Look | style | Motion | choice | ticker, cards, departure, stacked, drum, wave, diagonal | ticker |
| Look | dashboard | Dashboard | bool | clock + weather above the ticker (upright) | false |
| Look | orientation | Reading direction | choice | upright, left, right | upright |
| Look | font | Font | choice | auto, tiny, classic, bold, tall, big | auto |
| Look | theme | Theme | choice | amber, broadway, neon, matrix, ice, sunset, rainbow, vaporwave, custom | amber |
| Look | color | Text color | color | show_if {theme: custom} | [255, 180, 60] |
| Look | smooth | Smooth motion | bool | sub-pixel scrolling | true |
| Look | speed | Speed | number 0.25..3 x | 1x = 12 px/s | 1.0 |
| Look | hold | Pause on fit | number 0..10 s | | 3 |

Alerts (US, NWS) come automatically with weather when the location resolves to the US.
The host strips `feed_url` and `location` from the config it pushes to the panel (privacy; the panel never needs
them).

## 5. Host feeds

- Location: Open-Meteo geocoding (`geocoding-api.open-meteo.com/v1/search?name=...&count=1`), which also gives
  country code + timezone; for a bare 5-digit US ZIP with no result, fall back to `api.zippopotam.us/us/<zip>`.
  Cache per location string. Units `auto`: F for US/LR/MM, else C.
- Weather: Open-Meteo forecast (`current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,is_day`,
  `daily=temperature_2m_max,temperature_2m_min,weather_code,precipitation_probability_max`, `timezone=auto`).
  Refresh 15 min. WMO weather code -> icon token + short word ("Clear", "Partly cloudy", "Rain", ...).
- Alerts: `api.weather.gov/alerts/active?point=<lat>,<lon>` only when country == US; header
  `User-Agent: lumitron-host/<version> (+https://github.com/tjedwards/lumitron)`, `Accept: application/geo+json`.
  Refresh 5 min. Show `event` + "until <local time>" for severity Severe/Extreme (Moderate too for Warnings).
- News: official RSS: BBC World `https://feeds.bbci.co.uk/news/world/rss.xml`, NPR `https://feeds.npr.org/1001/rss.xml`,
  Guardian `https://www.theguardian.com/world/rss`, Ars `https://feeds.arstechnica.com/arstechnica/index`,
  HN via Firebase (`https://hacker-news.firebaseio.com/v0/topstories.json` + item JSON, top 8). Custom: http/https
  only. Streaming read capped at 512 KB, 10 s timeout, reject documents containing `<!DOCTYPE`/`<!ENTITY`, parse
  with `xml.etree.ElementTree`; RSS 2.0 and Atom. Top 8 titles, de-duplicated, ASCII-folded, trimmed to 150 chars
  on a word boundary with "...". Refresh 10 min.
- stdlib only (urllib.request, json, xml.etree, unicodedata); every fetch in a worker thread or `asyncio.to_thread`.
- ASCII folding: NFKD + map for smart quotes, dashes, ellipsis (`...`), degree (`{deg}`), bullets; drop the rest;
  escape literal `{`/`}` that are not known tokens by dropping them.
- Failure: keep last good data; drop weather older than 2 h and news older than 6 h. Log once per state change.
  Feed status (per feed: ok/error/age, resolved place name) in the daemon's local status API and shown in the
  marquee inspector as one status line.
- `[marquee] enabled = true` in config.toml (opt-out switch, like audio_link).
- Fetch only while the marquee scene is active (or within 10 min after it was), never in the background otherwise.

## 6. Wire: "marquee stream v1" (UDP 5011, scene-owned) -- FINAL

```
PC    -> panel  BPING\n
panel -> PC     BPONG Q 1\n
PC    -> panel  one datagram = header line + 0..N item lines, each ending in \n, <= 1200 bytes, ASCII only:
                Q 1 <set_id> <part> <parts>\n
                <kind> <prio> <ttl_s> <text>\n      (repeated)
```

- `1` = stream version; another version -> whole datagram ignored. Extra header fields ignored.
- `set_id` 1..65535 (changes whenever the set's content changes), `part` 0..parts-1, `parts` 1..8.
  `parts` = 0 (with `part` 0 and no item lines) = **clear**: drop all feed items now.
- Item: `kind` one lowercase letter, `prio` 0..9, `ttl_s` 1..86400, `text` printable ASCII (0x20..0x7E), at most
  160 bytes (longer is truncated by the panel), may contain `{token}` icons. Malformed item lines are skipped.
  Kinds: `w` weather now, `f` forecast, `a` alert (prio 9), `n` news, `i` other info, `s` structured status (not
  shown as text; space-separated `key=value`: `icon=<token> temp=<int> unit=F|C hi=<int> lo=<int>`). Unknown kinds
  are ignored.
- The panel assembles parts of one `set_id`; a datagram with a different `set_id` starts a new pending set; when
  all parts of the pending set have arrived it replaces the feed items (at the next item boundary on screen).
  At most 32 items.
- Host sends the full set on scene entry (`scene_seq` change), whenever it changes, and every 20 s; parts paced
  20 ms apart. Feed items expire on the panel `ttl_s` after the last complete set that contained them.
- Panel answers `BPING` with `BPONG Q 1`. No token (best effort, like 5005/5009/5010). Port open only while the
  scene runs.

Example datagram:
```
Q 1 4242 0 1
s 0 7200 icon=pcloud temp=72 unit=F hi=78 lo=61
w 0 7200 {pcloud} 72{deg}F Partly cloudy, feels 70{deg}
f 0 7200 Tomorrow {rain} 64{deg}/55{deg} 70% rain
a 9 3600 {warn} Wind Advisory until 6:00 PM
n 0 21600 BBC: Example headline about something
```

## 7. Tests

- Firmware: `check_runtime.py` runs the scene headless on 21x32/21x31/11x16 for every style x orientation, checks
  power budget, hash stability, no exceptions; receiver parse/assembly unit checks; font sanity (every printable
  ASCII has a glyph, heights consistent); `bundle.py --size` stays in budget.
- Host: feed parsers against canned JSON/RSS fixtures (no network in tests), packet formatting/splitting,
  ASCII folding, sender start/stop on scene change, config round trip, UI text option.
- Visual: render each font and each style to a PNG contact sheet for human review.
