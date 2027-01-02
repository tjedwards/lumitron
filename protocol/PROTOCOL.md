# Lumitron panel <-> PC protocol

The single source of truth for the wire contract between the panel firmware (`firmware/`) and the PC companion
(`host/`). Golden messages are in [`fixtures/`](fixtures/) and are checked on both sides:

- firmware: `firmware/tools/protocol_fixtures.py` drives the real `lumitron_control.Control` in the desktop simulator
  (run by `tools/check_runtime.py`; `--write` regenerates the fixtures);
- host: `host/tests/test_protocol_fixtures.py` checks the client and the keys the host reads.

A change to the wire lands in one commit with PROTOCOL.md, the fixtures and both sides.

## 1. Versioning: `proto`

- **`proto`** is one integer for the whole contract. Current value: **1** (`firmware/lumitron_control.py` `PROTO`,
  `host/src/lumitron_host/lumitron_client.py` `SUPPORTED_PROTOS`).
- The panel reports it in `BPONG` (discovery) and as **`v`** in **every** UDP 5007 and TCP 5008 reply, errors
  included.
- **"Contract v2" is not a protocol version.** It was the name of a design revision in the 2026-12 refactor.
  Every change it made was additive, so the wire stayed at `proto` 1. Firmware
  from before that revision still speaks `proto` 1, which is why the host also pushes the legacy `status_led_level`
  key. Don't use "contract v2" for anything new; say "proto N".

### Rules for changing the contract

1. **Prefer additive changes under the same `proto`:** new optional request args, new reply keys, new commands, new
   config keys. Receivers ignore unknown keys and must tolerate missing optional ones. This needs no version bump.
2. **Bump `proto` only for breaking changes:** removing or renaming a key or command, changing a type or meaning, or
   changing framing.
3. **Skew rule: the host learns N+1 one release before firmware emits it.** Panels update themselves (every ~6 h);
   PCs may lag (Windows installs at next login, Linux by hand). So:
   - release K: the host accepts N and N+1 (`SUPPORTED_PROTOS = (N, N+1)`); firmware still emits N;
   - release K+1 at the earliest: firmware emits N+1. Hosts on release K already understand it.
   - The host keeps accepting N-1 for at least one release after the firmware moved on, so a panel that hasn't updated
     yet (offline, update deferred) keeps working.
   - Add N+1 to `SUPPORTED_PROTOS` only once this file defines N+1.
4. A host that sees a `proto` it doesn't support ignores that panel and logs it once (`lumitron.py` `_on_pong`).

## 2. Transports

| Port | Transport | Purpose | Owner |
|---|---|---|---|
| 5007 | UDP, JSON datagrams < 1.4 KB | discovery, state, commands, events | coordinator (`lumitron_control.py`) |
| 5008 | TCP, JSON lines | config push/read/check, scene catalogue, show_picture, update | coordinator (`lumitron_control.py`) |
| 80 | TCP, HTTP/1.1 | local phone web remote, PIN pairing, JSON API | coordinator (`lumitron_http.py`) |
| 5353 | UDP, multicast | mDNS A-record responder (`<hostname>.local`) | coordinator (`lumitron_mdns.py`) |
| 5005 | UDP, text | mouse stream for the `mouse` scene | scene (`lumitron_mouse.py`) |
| 5006 | UDP, binary | screen mirror for the `screen` scene | scene (`demo_screenshot.py`) |
| 5009 | UDP, text | system telemetry for the `lava` scene | scene (`lumitron_telemetry.py`) |
| 5010 | UDP, text | audio stream for the `aurora` scene | scene (`lumitron_audiolink.py`) |
| 5011 | UDP, text | marquee feed stream for the `marquee` overlay (or legacy `marquee` scene) | overlay / scene (`lumitron_marquee_link.py`) |

Ports 5005, 5006, 5009, and 5010 are open only while their scene runs; port 5011 is open while the `marquee` overlay is enabled (or the legacy `marquee` scene runs).

### Auth

If the board has a control token (`control_token` in `device.json`, written by "Set up panel over USB"; legacy:
`CONTROL_TOKEN` in `local_secrets.py`), every UDP 5007 request
and every TCP 5008 header must carry `"token": "<value>"`. A wrong or missing token gets
`{"ok": false, "error": "bad token", "v": 1}` (UDP replies also carry `id`). Discovery (`BPING`) needs no token. The
token is a LAN guard against accidental control from another PC, not strong security: it travels in clear text.

## 3. Discovery (UDP 5007)

```
PC    -> panel  BPING\n
panel -> PC     BPONG C <cols> <rows> <boot_id> <device_id> <proto>\n
```

- `C` = coordinator. `cols`/`rows` = usable panel size (e.g. `21 31`). `boot_id` = random int, new on every boot.
  `device_id` = 12-hex factory chip ID (`desktop` in the simulator). Fixture: [`fixtures/discovery.json`](fixtures/discovery.json).
- The PC sends **unicast** probes (ARP neighbours first, then a paced /24 sweep): broadcast replies are often dropped by
  host firewalls.

## 4. Commands (UDP 5007)

Request: one JSON object per datagram.

```json
{"id": 7, "cmd": "<name>", "...args": "...", "token": "<if set>"}
```

Reply: one JSON object, `{"id": 7, "v": 1, "ok": true, ...}` or `{"id": 7, "v": 1, "ok": false, "error": "<text>"}`.

- `id` is a positive int chosen by the PC (it echoes back); the PC matches replies by `id` and resends on timeout
  (default 0.4 s, 3 tries), so **every command must be idempotent for a repeated `id`**: leases are absolute
  (`for_s` from now) and repeating a leased `play` extends it.
- Unknown `cmd`: `{"ok": false, "error": "unknown cmd"}`. Malformed JSON is dropped silently.
- Accepted action commands (all except `hello`, `state`, `led`, `diag`) flash the status LED white once.

| cmd | args | reply extras | effect |
|---|---|---|---|
| `hello`, `state` | `away?` (bool, optional) | the state object (section 4.1) | read-only; if `away` is a bool, records whether the host user is away (screen locked or idle >= N min, default 10) for OTA auto-install (stale on the panel after 5 min; ignored by older proto-1 firmware) |
| `play` | `scene`, `for_s?`, `params?` | `scene` | without `for_s`: set the in-RAM selection and play it (the PC persists it with a config push). With `for_s`: a lease; the selection resumes afterwards. Unknown scene -> `"unknown scene"` |
| `release` | - | `released`, `selection` | end any play lease now |
| `dim` | `level` 0..1 or `null`, `fade_ms?`, `for_s?` | `dim` | with `for_s`: dim lease; without: manual dim; `null` clears both. Only replace mode (`mode: "cap"` is refused) |
| `overlay` | `name`, `show?`, `cfg?`, `for_s?` | - | show/hide/configure an overlay (`clock`, `marquee`); with `for_s` a lease on top of the config |
| `preview` | `invert_x?`, `invert_y?`, `landscape?`, `show_orientation?`, `for_s?` (default 30) | `orientation`, `show_orientation` | orientation preview lease (`landscape` additive under proto 1) |
| `event` | `name`: `sleep`/`shutdown`/`resume`/`presence`, `value?` | `rail` | `sleep`/`shutdown` -> USB power budget now; `resume` -> main; `presence` is recorded |
| `reload` | - | - | re-read `lumitron.json` at the next scene boundary |
| `diag` | - | `boot`, `temp_c`, `max_c`, `up_s`, `heap`, `exec_largest`, `dram_free`, `dram_largest`, `driver`, `perf` (section 4.2) | read-only: why the panel last started, its chip temperature, memory, LED driver, and live frame performance. Added under proto 1: older firmware answers `"unknown cmd"` |
| `led` | `color` [r,g,b] or `null`, `pattern?` solid/blink/breathe/flash, `period_ms?`, `for_s?` (default 10) | `led` | debug override of the status LED; `null` clears |
| `picture` | `action`: `dismiss` / `replay` | `picture` (as in 4.1), `play_s` (replay) | the last share-code picture (section 5.2): `dismiss` turns the badge off and stops it if it is playing; `replay` plays it again (`"no picture"` if none) |
| `update` | `action`: `check` / `install` / `dismiss` / `settings`; `auto?`, `channel?` (settings); `usb_ok?` (install: update without main power, user confirmed) | `update` (as in 4.1) | OTA "Check now" and settings, [`OTA.md`](OTA.md) section 11. Added under proto 1: older firmware answers `"unknown cmd"` |

Removed in the 2026-12 refactor (refused as unknown or invalid): `next`, `dim` with `mode: "cap"`.

Leases use the panel's monotonic clock and are capped at 5 days. If the PC dies, every lease expires and the panel
returns to its selection.

### 4.1 State object

Returned by `hello` and `state`. The host reads at least the keys in `host/src/lumitron_host/lumitron_state.py`
`REPORTED_KEYS`; the fixture test fails if one disappears.

| key | type | meaning |
|---|---|---|
| `scene` | str or null | running scene; `"random"` while the random selection plays one of its rounds |
| `playing` | str, optional | only while `scene` is `"random"`: the scene that round is playing |
| `scene_seq` | int | +1 when a newly switched-to scene presents its first frame |
| `pending` | str or null | scene being switched to |
| `scene_error` | `{scene, error}` or null | last failed switch/crash; cleared by the next successful switch |
| `selection` | `{scene}` | the selection in RAM |
| `scenes` | [str], optional | legacy: the selectable scene names. Left out when the reply would not fit one datagram (`lumitron_control.encode_reply`, 1400 bytes); read the names from the TCP `scenes` catalogue (section 5) instead |
| `scenes_hash` | 8-hex | FNV-1a hash of the selectable scene names; changes whenever they do. The host fetches the TCP catalogue again when it changes (and on a new `boot_id` or `config_hash`). Added under proto 1: absent on older firmware |
| `rail` | `main` / `usb` | power budget in force |
| `budget_ma`, `est_ma` | int | LED current budget and estimate |
| `dim` | float | effective master dim |
| `manual_dim` | float or null | manual dim, if any |
| `overlays` | object | overlay states (e.g. `{"clock": true}`) |
| `clock` | object or null | how the clock is drawn now (`layout`, `anchor`, `blocking`, `opacity`), null without a clock |
| `orientation` | `{invert_x, invert_y, landscape}` | effective orientation (`landscape` additive under proto 1) |
| `cols`, `rows` | int | active logical panel dimensions (swapped when `landscape` is true; additive under proto 1) |
| `time_valid` | bool | NTP time set |
| `config_hash` | 8-hex or null | FNV hash of the loaded config file (null when none is loaded) |
| `boot_id` | int | as in BPONG |
| `device_id` | str or null | chip ID (null in the simulator) |
| `uptime_s` | int | seconds since boot |
| `presence` | any | last `event presence` value |
| `led` | str or null | status LED base/mode: `updating` / `error` / `ok_pc` / `ok` / `override` / `flash`; null without LED |
| `heap` | int | free heap (MicroPython only) |
| `picture` | `{w, h, frames, badge}` or null | the last share-code picture kept in RAM (section 5.2), `badge` = the corner badge is lit; null since boot |
| `version` | str | running firmware version (`"0.4.1"`), `"dev"` outside the OTA slot layout ([`OTA.md`](OTA.md) section 11) |
| `channel` | str | update channel, `stable` / `beta` |
| `update` | object or null | OTA status: `state`, `available`, `reason`, `last_check`, `progress`, `auto`, `slot`, `trial`, `event`, `hold`, `key` ([`OTA.md`](OTA.md) section 11); null on firmware without an updater |

**Reply size.** The state reply must fit one UDP datagram (section 2). Its size no longer grows with the number of
scenes: `scenes` is sent only while the whole reply fits, and the host takes the names from the TCP catalogue keyed on
`scenes_hash`. Every host release reads `state.scenes` only as a fallback until that catalogue has loaded (old firmware
without TCP `scenes`, or the first poll), so a reply without it is safe for all hosts and needs no `proto` bump; the
firmware may stop sending it altogether once hosts from before `scenes_hash` are gone. Everything else has a
scene-independent budget of 1100 bytes (`check_dim_and_state` in `firmware/tools/check_runtime.py`): a new state key
must fit in it, or go into its own command (as `diag` did).

### 4.2 Diagnostics (`diag`)

Why the panel last started, and how warm its chip runs (`firmware/lumitron_diag.py`). Its own command because the
state reply has no room left under the UDP limit. The PC reads it once per `boot_id` and logs one line
(`lumitron_state.describe_boot`).

| key | type | meaning |
|---|---|---|
| `boot.cause` | str or null | `machine.reset_cause()`: `power` / `hard` / `wdt` / `soft` / `deepsleep` / `unknown`; null in the simulator |
| `boot.why` | str or null | set when the firmware reset on purpose: `heap <N>k` (low GC heap free KB; legacy: `heap`), `exec <N>k` (low executable/viper heap largest block KB), `update`, `trial`, `crash <ExceptionType>` (the coordinator died; slotboot reset the board), or plain `crash` (an early boot crash before the coordinator could say why, from slotboot's crash counter) |
| `boot.prev_up_s`, `boot.prev_temp_c`, `boot.prev_max_c` | int or null | the previous boot's uptime, last and hottest chip temperature (C), saved to RTC memory every 30 s |
| `boot.prev_scene` | `{name, stage, from}` or null | the scene the previous boot was on when it restarted, saved the moment it changes: `stage` = `load` (importing it), `start` (loaded, before its first frame) or `play`; `from` = the scene before it. Null after a real power cut, or when the previous boot never started a scene |
| `temp_c`, `max_c` | int or null | chip temperature now and the hottest since this boot (`esp32.mcu_temperature()`, whole C) |
| `up_s` | int | seconds since boot |
| `heap` | int or null | GC heap free (bytes); null in the simulator |
| `exec_largest` | int or null | the executable (viper code) heap's largest free block (bytes): the coordinator resets below `LOW_EXEC_KB` (16 KB). Null in the simulator |
| `dram_free` | int or null | total free internal ESP-IDF data SRAM (`esp32.HEAP_DATA`, excluding PSRAM) used by Wi-Fi/lwIP/DMA (bytes); null in the simulator (additive under proto 1) |
| `dram_largest` | int or null | largest contiguous free block in internal ESP-IDF data SRAM (bytes); null in the simulator (additive under proto 1) |
| `driver` | str | active LED output driver (`"rmt"` on ESP32 MicroPython, `"mock"` in the simulator; additive under proto 1) |
| `perf` | object or null | current scene's frame performance snapshot (`n`, `fps`, `p50_ms`, `p95_ms`, `max_ms`, `overruns`, `hitches`, `scene_avg_ms`, `scene_max_ms`, `out_avg_ms`, `out_max_ms`), falling back to the previous 30 s window until at least 5 paced frames are collected; null when no scene is running (additive under proto 1) |

MicroPython reports a brownout as `power`, exactly like a real power-on. RTC memory tells them apart: a real power cut
empties it, so `prev_*` are null, while a brownout usually leaves it intact. A `power` boot with `prev_up_s` set was
most likely a brownout.

The PC keeps a per-scene tally of unexpected restarts (crashes, watchdog, likely brownouts, low-memory
restarts, unexplained hard resets; not updates or power-ons) in its state cache, once per `boot_id`, and shows it in
its local API as `restarts`. Without `prev_scene` it uses the scene it last saw itself (`source: "pc"`).

## 5. Config and catalogue (TCP 5008)

One client at a time (a second gets `{"ok": false, "error": "busy"}`). The PC sends one JSON header line, plus a body
for config commands; the panel answers with one JSON line (always with `v`) and closes. Every read/write times out
after 5 s.

| header | body | reply |
|---|---|---|
| `{"cmd": "scenes"}` | - | `{"ok": true, "scenes": [{name, title, kind, max_brightness, hdr, needs_pc, options?, orientations?}, ...]}`; `kind` = ambient / clock / live; optional `orientations` restricts a scene to `["portrait"]` or `["landscape"]` (omitted = supports both); optional `options` lists per-scene option descriptors (`key`, `label`, `type`: `choice`/`number`/`bool`/`color`/`text`, `default`, and optional `group`, `nullable`, `show_if`, `choices`, `min`/`max`/`step`/`unit`, or `max_len`/`placeholder` for `text`). `show_if` may be a key/array of keys (all truthy) or an object `{key: value \| [values]}` (shown while each option equals one of the values); `group` draws a sub-header when it changes. These fields are additive under `proto` 1. |
| `{"cmd": "get_config"}` | - | `{"ok": true, "hash": "<8 hex or null>", "config": {...}}`; returns the persisted `lumitron.json` object (`{}` if none). Used by the PC companion to pull edits made from the phone web remote without overwriting them. Added under `proto` 1: older firmware answers `"unknown cmd"` |
| `{"cmd": "check_config", "len": N}` | N bytes of JSON | `{"ok": true}` or `{"ok": false, "error": "invalid config: ..."}`; validation only, nothing written |
| `{"cmd": "put_config", "len": N}` | N bytes of JSON | `{"ok": true, "hash": "<8 hex>"}`; written atomically (`.tmp` + rename), applied live |
| `{"cmd": "show_picture", "fmt": 1, "len": N}` | N bytes: a picture (section 5.2) | `{"ok": true, "play_s": <lease s>}`, or `"picture is WxH, this panel is CxR"`, `"unknown fmt"`, `"bad length"`, ... |
| `{"cmd": "update", "action": "check"\|"install"\|"dismiss"\|"settings", ...}` | - | `{"ok": true, "update": {...}}` (mirrors UDP `update`, [`OTA.md`](OTA.md) section 11). Added under proto 1: older firmware answers `"unknown cmd"` |
| anything else | - | `{"ok": false, "error": "unknown cmd"}` |

`len` must be an int, 1..16384 (`MAX_CONFIG_BYTES`, and `lumitron_picture.MAX_BODY` for `show_picture`); the header
line is at most 256 bytes. The `scenes` catalogue leaves out hidden `kind: "notify"` scenes (today `picture`); they
can't be selected (`play` answers `"unknown scene"`, a config selecting one is invalid).

### 5.1 Config document (`lumitron.json`)

The PC's `~/.config/lumitron/lumitron.json` is the source of truth; the host pushes it minus PC-only keys (`pc`,
`version`). The panel validates with `Coordinator.validate_config`. Main keys:

```
{
  "selection": {"scene": "forest", "overlays": {"clock": {...}, "marquee": {...}}},
  "brightness": {"standard": 0.8, "hdr": 1.0},
  "scenes": {"forest": {"brightness": 0.6, "hdr": null, "clock": {...}, "marquee": {...}, "params": {...}}},
  "orientation": {"invert_x": false, "invert_y": false, "landscape": false},
  "status_led": {"level": 0.1, "states": {"wifi": {"color": [255, 96, 0], "n": 2}}},
  "status_led_level": 0.1,          // legacy alias of status_led.level, still pushed for old firmware
  "fade_ms": 800
}
```

Brightness: `brightness.standard` / `brightness.hdr` are a master dimmer. A scene's `scenes.<name>.brightness` /
`.hdr` is relative to them: the panel shows `per-scene x global` (`null` or absent = 1.0, i.e. just the global level).
The clock's own `brightness` (its digit peak) is also multiplied by `brightness.standard`; its box/shadow `opacity`
darkens the scene's output and is not scaled again. Firmware before this rule used a per-scene value *instead of* the
global one, and the clock ignored the global value. Keys and types are unchanged, so this stays under `proto` 1: the
host computes nothing from it, and a mismatched pair only differs in brightness while the global value is below
100 %: overridden scenes and overlays (clock, orientation preview, picture badge) look brighter on older firmware.

Removed keys still found in old files (`playlist`, `shuffle`, `schedule`, `brightness_curve`, `usb_scene`, `dim_cap`,
config-level `dim`) are dropped by the host's push compiler and ignored (logged once) by the firmware. The LED power
budget is per board and lives in `device.json` on the panel, not in this document.

### 5.2 Share-code pictures (`show_picture`)

Added under proto 1 (additive: older firmware answers `"unknown cmd"`, possibly resetting the connection before the
host has sent the whole body; the host reports both as "firmware too old"). The PC decodes a share code
([`SHARECODE.md`](SHARECODE.md)), fits it to the panel's `cols x rows` (section 6 there) and sends it; **the panel never
inflates anything**.

- Header `fmt` is the share-code format whose *body* layout the payload uses: **1** = `SHARECODE.md` section 3, with
  these extra rules: `w x h` must equal the panel's `cols x rows` exactly; only an explicit palette (`pal` 1..16, the
  PC expands built-in palettes); the same still/animation, delay and length rules. Any other `fmt` gets
  `"unknown fmt"`. A later format sends its own `fmt` (only after this file defines it).
- Row 0 of the body is the panel's **top** row (the panel's own coordinates have y = 0 at the bottom, so it draws
  `panel_y = rows - 1 - row`), left to right, as in the screen mirror (section 7).
- The panel reads the body into one preallocated buffer, keeps the picture in RAM (lost on reboot) and plays the
  hidden `picture` scene as a lease: still = 8 s, animation = `loops` (0 = 3) x `frames` x `delay_ms`, capped at
  60 s, plus the fade. Then the selection resumes and a small pulsing badge (top-right corner, overlay `picture`)
  stays lit until UDP `picture` `{"action": "dismiss"}`. While the picture plays, the badge and the clock overlay are
  hidden. A new picture replaces the old one (and restarts playback).
- `dismiss` also drops a picture still waiting behind a fade-out. `picture` is a `notify` scene: it is never in a
  `scenes` list (TCP or UDP `state`), never a valid selection, and `play scene=picture` is refused.
- PC side: while the panel reports `scene` or `pending` = `picture`, the daemon does not re-assert the selection. While
  the daemon holds its own scene lease (screen mirror, lock/idle `blank`), `POST /lumitron/share` answers 409 and
  sends nothing, so a picture never wakes a locked screen.
- Indices `>=` the palette size draw black on the panel; the PC has already rejected such codes.
- Do-not-disturb hours don't exist on the panel yet; when they do, a picture arriving during them only queues
  (badge on) and plays when they end (TODO in `firmware/lumitron_picture.py`).

## 6. Mouse stream (UDP 5005, `mouse` scene)

```
PC -> panel   M <dx> <dy> <wheel> <buttons> <clicks>\n     (evdev counts, +dy = down)
PC -> panel   BPING\n
panel -> PC   BPONG\n                                    (the PC accepts any reply starting with BPONG)
```

No token, no `proto`: it is a best-effort stream. After 3 s without packets the scene falls back to its offline
animation.

## 7. Screen mirror (UDP 5006, `screen` scene; "screen protocol v1")

```
PC -> panel   BPING\n
panel -> PC   BPONG S <cols> <rows> <boot_id>\n           (boot_id changes whenever the scene restarts: re-send)
PC -> panel   'F' <seq:u8> <flags:u8> <y0:u8> <n:u8> + n * cols * 3 bytes sRGB
```

`y0` = first row (0 = top), `flags` bit0 = END (display now), bit1 = FULL (full-frame refresh). Bands stay under
~1.4 KB to avoid IP fragmentation; only changed rows are sent. "v1" here is local to this stream; it is versioned
separately because the scene owns the port, and a change to it follows the same skew rule.

## 8. Telemetry stream (UDP 5009, `lava` scene; "telemetry stream v1")

```
PC -> panel   T 1 <cpu_x10> <temp_c_x10> <rx_kbs> <tx_kbs> <mem_x10>\n
```

Sent every 500 ms (2 Hz by default, configurable 0.5..5 Hz) as a single ASCII datagram, send-only on the host (no
reply or receive loop).

- `1`: local telemetry stream version ("telemetry stream v1"; additive under `proto` 1 — old hosts simply never send
  and the lamp runs standalone).
- `cpu_x10`: int `0..1000`, aggregate CPU busy percentage x 10 (clamped).
- `temp_c_x10`: int `0..1500` (CPU package temperature in C x 10, clamped), or `-1` if unavailable.
- `rx_kbs` / `tx_kbs`: non-negative ints, aggregate network receive/send KB/s (`1 KB = 1024 bytes`) over the sampling
  window.
- `mem_x10`: int `0..1000` (RAM used percentage x 10, clamped), or `-1` if unavailable.
- Example: `T 1 342 615 1240 85 480\n`.

No token, no `proto`: it is a best-effort stream (same rationale as the mouse stream). After 6 s without packets the
`lava` scene falls back to its standalone animation, so the host stops simply by not sending.

Privacy: the host sends only aggregate system numbers, unicast to the paired panel's IP, and only while `lava` is
active. Users can opt out on the PC via `[telemetry] enabled = false` in `config.toml`, or on the panel via the
scene's "React to PC" option.

## 9. Audio stream (UDP 5010, `aurora` scene; "audio stream v1")

```
PC    -> panel  A 1 <level> <flux> <b0> <b1> <b2> <b3> <b4> <b5> <b6> <b7>\n
PC    -> panel  BPING\n
panel -> PC     BPONG A 1\n
```

Single ASCII datagram, newline-terminated, at most 64 bytes, send-only on the host (no receive loop).

- `1`: local audio stream version ("audio stream v1"; additive under `proto` 1 — packets with another version are
  ignored, and old hosts simply never send so the aurora runs standalone).
- All 10 values are integers `0..255` (the panel clamps out-of-range integers; any non-integer field or fewer than
  12 fields causes the whole packet to be ignored; extra trailing fields are ignored for forward compatibility):
  - `level`: overall loudness after the host's slow AGC (`0` = silence).
  - `flux`: onset / beat strength (positive spectral flux, AGC'd); a drum hit gives a short spike.
  - `b0..b7`: 8 log-spaced frequency bands (roughly 60–120, 120–250, 250–500, 500–1k, 1k–2k, 2k–3k, 3k–4.5k,
    4.5k–7 kHz), each with its own slow AGC so quiet and loud material both read well (`b0` = bass).
- Rate: the host sends at `hz` (default 30, configurable 5..40) while sound is present. Once output has been silent
  (`level` = 0 after gating) for 2 s, the host drops to 2 Hz keepalives with all values 0, and returns to full rate
  on sound.
- Panel receiver: live while a packet arrived within the last 3000 ms (`LIVE_TIMEOUT_MS = 3000`); otherwise
  standalone. Each frame drains up to 16 queued packets, keeping the newest `level`/`b0..b7` and the MAX `flux` seen
  across the drained packets so 30 Hz onsets are not lost.
- Example: `A 1 180 42 210 190 140 95 70 45 25 10\n`.

No token, no `proto`: it is a best-effort stream (same rationale as the mouse and telemetry streams).

Privacy: raw audio never leaves the PC process — only these 10 numbers are sent, unicast to the paired panel's IP,
and capture runs only while `aurora` is the active scene, the PC link is enabled, and the session is unlocked /
awake. Users can opt out on the PC via `[audio_link] enabled = false` in `config.toml`, or on the panel via the
scene's "React to music" option.

## 10. Marquee stream (UDP 5011, `marquee` overlay / scene; "marquee stream v1")

```
PC    -> panel  BPING\n
panel -> PC     BPONG Q 1\n
PC    -> panel  Q 1 <set_id> <part> <parts>\n
                <kind> <prio> <ttl_s> <text>\n      (0..N item lines)
```

Each datagram is ASCII, newline-terminated (`\n` after the header and after every item line), and at most **1200 bytes**.

- `1`: local marquee stream version ("marquee stream v1"; additive under `proto` 1 — datagrams with another version
  are ignored, and extra header fields are ignored for forward compatibility).
- `set_id`: integer `1..65535`, a stable 16-bit hash of the item set content (changes whenever the set changes).
- `part`: `0..parts-1`; `parts`: `1..8`.
- **Clear**: `parts` = `0` (with `part` = `0` and no item lines) drops all feed items immediately.
- Item line:
  - `kind`: one lowercase ASCII letter (`w` weather now, `f` forecast, `a` alert with `prio` 9, `n` news, `i` other
    info, `s` structured status not shown as text: space-separated `key=value` pairs
    `icon=<token> temp=<int> unit=F|C hi=<int> lo=<int>`). Unknown kinds are ignored.
  - `prio`: integer `0..9`.
  - `ttl_s`: integer `1..86400`; items expire on the panel `ttl_s` after the last complete set that contained them.
  - `text`: printable ASCII (`0x20..0x7E`), at most 160 bytes (longer is truncated by the panel); may contain `{token}`
    icon markers (`{sun}`, `{moon}`, `{cloud}`, `{pcloud}`, `{rain}`, `{snow}`, `{storm}`, `{fog}`, `{wind}`, `{deg}`,
    `{up}`, `{down}`, `{warn}`, `{news}`, `{heart}`, `{star}`, `{note}`, `{dot}`, `{tree}`, `{gift}`, `{bell}`,
    `{snowman}`, `{smile}`, `{fire}`, `{check}`; a panel drops tokens it does not know). Malformed item lines are
    skipped.
- Assembly: the panel assembles parts of one `set_id`; a datagram with a different `set_id` starts a new pending set;
  when all parts arrive it replaces the feed items (at most 32 items).
- Rate: the host sends the full set on scene entry (`scene_seq` change), whenever content changes, and every 20 s,
  pacing parts 20 ms apart.
- Example datagram:
  ```
  Q 1 4242 0 1
  s 0 7200 icon=pcloud temp=72 unit=F hi=78 lo=61
  w 0 7200 {pcloud} 72{deg}F Partly cloudy, feels 70{deg}
  f 0 7200 Tomorrow {rain} 64{deg}/55{deg} 70% rain
  a 9 3600 {warn} Wind Advisory until 6:00 PM
  n 0 21600 BBC: Example headline about something
  ```

No token, no `proto`: it is a best-effort stream (same rationale as ports 5005, 5009, and 5010). The panel answers
`BPING` with `BPONG Q 1`. Port 5011 is open while the `marquee` overlay is enabled (or the legacy `marquee` scene runs).

Standalone RSS & privacy: the panel fetches configured RSS/Atom news (`news` presets, Hacker News RSS, or up to four
custom `http`/`https` URLs in `feed_url`) directly over Wi-Fi whenever the PC UDP 5011 stream is inactive, and
seamlessly defers to the PC UDP 5011 stream whenever a PC is active (incoming PC packets immediately clear standalone
RSS items). `feed_url` is synced to the panel in `lumitron.json` so custom RSS feeds work without a PC, while
`location` stays host-only for privacy (the host's push compiler strips `location` from `selection.overlays.marquee`,
`scenes.<name>.marquee`, and legacy `scenes.marquee.params` before pushing `lumitron.json`). On the PC, only the
configured location string / resolved coordinates leave the machine (to Open-Meteo geocoding/forecast, zippopotam.us
for 5-digit US ZIP fallback, and `api.weather.gov` for US alerts); news is fetched only from the chosen feed (official
RSS, Hacker News Firebase API, up to four user `http`/`https` URLs in `feed_url`, or, for `local`, a Google News
search for the resolved place name, so that name goes to `news.google.com`). Feeds are fetched on the PC only while
the `marquee` overlay is enabled or the `marquee` scene is active (or within 10 min after) and the session is
unlocked / awake. Users can opt out on the PC via `[marquee] enabled = false` in `config.toml`.

## 11. Local phone web remote (HTTP 80, mDNS 5353)

The panel runs a minimal HTTP/1.1 server (`firmware/lumitron_http.py`, port 80) and mDNS responder
(`firmware/lumitron_mdns.py`, `<hostname>.local`, where hostname defaults to `lumitron-<last4hex>` or a sanitized
`device.json` `name`) so a phone on the same LAN can control the panel whether or not a PC is running.

- **Auth:** Same `control_token` as UDP 5007 / TCP 5008, sent in `X-Lumitron-Token` (or `Authorization: Bearer ...`).
  Two ways to pair:
  1. Scan the QR code from Lumitron Manager (`http://<host>/#t=<token>` — fragment is saved to `localStorage` and
     removed from the URL immediately);
  2. Open `http://<host>/` directly and request a 4-digit PIN (`POST /api/pair/start`), shown on the panel in the small
     clock font (`ov_pin.py`, 60 s expiry, rate-limited), and exchange it (`POST /api/pair/verify`) for the token.
- **Phone override:** While the PC holds a transient lease (e.g. lock/idle `blank`, `dim`, or `screen`), the phone UI
  warns the user and offers an explicit override (`POST /api/cmd {"cmd": "override", "active": true}`), which releases
  active leases and suppresses automatic PC lease renewals (`for_s`) until PC presence changes, `event resume`, an
  explicit non-lease PC command, or the phone clears override.
- **Config sync:** Phone edits persist to `lumitron.json` on the panel (updating `config_hash`). When the PC daemon
  next polls and sees `config_hash` changed while its own local file did not, it calls TCP `get_config` and merges
  panel keys into `~/.config/lumitron/lumitron.json`, keeping PC-only keys (`pc`, `version`, and stripped marquee
  `location`).

## 12. Not covered yet

OTA updates (the feed, the manifest, slots, the `update` command and state keys) are specified in
[`OTA.md`](OTA.md). The panel's `device.json` (profile, power, Wi-Fi, token, update settings) is described in `firmware/README.md`
and OTA.md section 7; it is written over USB by "Set up panel over USB" or `firmware/tools/provision.py`, not over
this protocol. Share codes themselves (the text format) are in [`SHARECODE.md`](SHARECODE.md).
