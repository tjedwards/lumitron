# Lumitron roadmap (OTA updates, Windows, more displays)

Where the project is going and the design decisions behind it. Section 0 lists decisions that override the design
sections below where they conflict.

## Status

| Wave | Work | Status |
|---|---|---|
| A | One repo: `firmware/`, `host/` (package `lumitron_host`, CLI `lumitron`), `protocol/` | done |
| A | `protocol/PROTOCOL.md` + golden fixtures checked by both sides; `v` on every reply; `proto` skew rule (the host learns N+1 one release before firmware emits it; prefer additive changes) | done |
| A | CI (ubuntu; windows informational), firmware bundle allowlist (`firmware/tools/bundle.py`), legacy demos in `firmware/archive/`, hardware scripts in `firmware/tests/` | done |
| A | Per-board data in the board's own `device.json` (first piece of provisioning) | done |
| B | `displays/` split | done |
| B | `oslayer/` split (Linux adapters + Windows stubs naming the Win32 APIs), incl. the full Windows mapping below | done |
| B | UI host: isolate `org.kde.layershell` into Linux-only QML wrappers; a PySide6 `QQmlApplicationEngine` host so the same QML runs on Windows | done |
| B | Share codes (format below) | done |
| C | OTA design + manifest schema, release pipeline + Pages feed + Windows installer, updater code | done |
| D | Windows port is code-complete (Win32 adapters, tray app with the daemon in-process, CI on windows-latest, screen mirror, mouse scene, hot corner, audio outputs); remaining: a full install and self-update run on a real Windows 11 PC | in progress |
| D | DDC/CI backend (`displays/ddcci.py`): brightness on Linux + Windows, profiles, `lumitron displays`; OMEN 27q profile is an unprobed draft | done |
| D | "Set up panel" over USB + dev `tools/provision.py` | done (D3) |

## 0. Decisions that override later sections

**OTA (replaces section 5 mechanics)**
- `/slot_a`, `/slot_b` app directories. One atomic pointer `slot.json` (`active`, `prev`, `trials_left`), written via
  `os.rename`.
- `boot.py` is frozen (about 50 lines, never updated over the air). It puts the active slot first on `sys.path`, arms
  `machine.WDT` during a trial, and runs `main` inside `try/except BaseException: machine.reset()`. When `trials_left`
  hits 0 it falls back to `prev`.
- `updater.py` lives inside the slot, so it rolls back with the app.
- Bundle = BUNDLE_FILES allowlist only. Install into an empty slot, so stray `.py` files can't shadow `.mpy`; the
  manifest prunes deleted files. CI asserts bundle < 30% of LittleFS.
- Gates before installing:
  - `time_valid()` (NTP set);
  - rail == main, never USB (brownout risk);
  - 03:00-05:00 local, or a manual "Check now".
- While updating: blank the LEDs, `gc.collect()` before TLS, stream downloads in 1-2 KB chunks, keep a capped
  `bad_versions` list.
- `firmware.json` is Ed25519-signed (public key in the frozen boot layer), in addition to HTTPS. Measure verify time
  on the board at G4a. The manifest also carries `sys.implementation._mpy` plus the pinned MicroPython build (exact
  `ESP32_GENERIC_S3` variant + sha256).
- Recovery: hold the BOOT button at power-on for recovery mode (Wi-Fi setup, safe slot). Distinct LED codes for
  "rolled back" and "ABI mismatch".

**Host updates**
- Windows: per-user install (`%LOCALAPPDATA%\Programs\Lumitron`, no UAC). Installer URLs are accepted only from
  `github.com/tjedwards/lumitron/releases/download/`. Gift README covers SmartScreen and the firewall prompt.
- Linux self-update (0.5.1): a `uv tool` install updates to the signed release commit and restarts its systemd
  unit; a git checkout shows the update steps.

**Displays** — split capabilities:
- `panel_blank` (keeps HDMI up) vs `standby` (DPMS / 0xD6), `wake_wol`, `brightness`, `input_read`/`input_switch`,
  `volume`.
- DDC calls go through one worker thread with debounce.
- Windows EDID via `QueryDisplayConfig`/WMI. Explicit multi-monitor selection. Don't fight KDE PowerDevil over i2c.
- Ship `none` and brightness-only DDC first; 0xD6 deferred.
- Done in wave D2 (`host/src/lumitron_host/displays/`): `ddcci.py` (worker, backend, selection), `ddc_enum.py`
  (EDID enumeration + transports), `ddc_dimmer.py` (corner dimming through DDC). How it works:
  - **Transports.** Linux talks to `/dev/i2c-N` with the standard library. Windows uses `monitorcontrol`'s Dxva2
    wrapper, a win32-only dependency.
  - **PowerDevil.** It is not fought, in two ways:
    - In `[display] ddc_brightness = "auto"` on Plasma, lumitron leaves DDC brightness to PowerDevil. The KDE brightness
      slider already writes DDC through it, and parking uses KWin's dimming.
    - Every lumitron i2c transaction holds the same `flock()` that libddcutil/ddcutil take.
  - **Opt-in.** `ddcci` is never auto-selected (`backend = "ddcci"`).
  - **Not yet.** Input switching waits for probing on real hardware.

**Windows mapping additions**
- Audio outputs: Core Audio COM over `ctypes` (`oslayer/windows/audio.py`); Bluetooth remains hidden on Windows (`oslayer/windows/__init__.py`).
- `discovery.py`: no `/proc/net/arp`, no hard-coded gateway.
- Screen lock: `WTSRegisterSessionNotification`.
- Modern Standby: `RegisterPowerSettingNotification` (display state) + `SetThreadExecutionState`.
- No `add_signal_handler`.
- `platformdirs` for paths.
- Capture exclusion: `SetWindowDisplayAffinity`; `mss` or `windows-capture`, DPI-aware.
- `dbus-fast` only on Linux.
- Autostart via `HKCU\...\Run`.
- Tray, Manager, and hot-corner flyout (`oslayer/windows/hotcorner.py` polling pointer, `ui/inproc_hud.py` showing `CornerHud.qml` in-process, `oslayer/windows/dimmer.py` desktop dimming).

**Share codes (replaces 10a format details)**
- Same payload struct as the mailbox:
  - header with one version byte, w, h, frames, loop count, delay;
  - palette: up to 16 RGB888 entries, or a built-in palette id;
  - 4 bpp indices.
- zlib (with checksum). Decode caps: ≤16 KB, ≤64x64, ≤32 frames.
- Link `https://tjedwards.github.io/lumitron/p#<data>` for preview, with a "Send to Lumitron" button that opens
  `lumitron://p/<data>`, a scheme the PC app registers. Pasting the code also works.
- QR screenshot decoding deferred.

**Provisioning (replaces section 9 details)**
- All per-device data goes in one `device.json`: Wi-Fi, TZ offset/DST, profile, `control_token`, `channel`,
  `auto_update`. One-time fallback from `local_secrets.py`.
- PC app "Set up panel" uses a small pyserial raw-REPL helper (no esptool) to write it, saves `device_id` + token into
  the host's config, and checks LAN `BPING`.
- `esptool` flashing only in dev `tools/provision.py`.

**Planned**: a "Copy diagnostics" button (panel state + update status, host logs, EDID/VCP probe).

**Deferred**: Cloudflare mailbox (until share codes prove insufficient), DDC 0xD6, zxing QR decode, Bluetooth on
Windows, "Copy diagnostics" button.

---

> Note: Sections 1–10 below are historical design notes; section 0 and the code win where they differ.

## 1. Goals

- One public GitHub repo, `lumitron`, holding firmware + PC companion, so fixes reach all 4 panels.
- Panels and PC apps update themselves by polling, with no server of our own.
- PC app runs on Linux (KDE/Wayland, today) and Windows 11.
- Displays become pluggable: LG C6 (webOS), HP HyperX OMEN OLED 27q, generic DDC/CI monitors, and "no controllable display".

## 2. Repository layout

```
lumitron/
  firmware/                 MicroPython for the ESP32-S3-Zero (flat: mirrors the board)
    boot.py                 tiny, rarely changed: applies staged updates, rollback
    updater.py              tiny, rarely changed: polls feed, downloads, verifies
    lumitron_*.py, scenes.py, demo_*.py, archive/, tests/
    tools/                  build_mpy.py, bundle.py, check_runtime.py, lumitron_ctl.py, provision.py
    devices.py              built-in profile defaults only
  tools/
    release.py              repo-root release tool (builds manifests, dry-run)
  host/                     PC companion, package `lumitron_host`
    pyproject.toml, uv.lock
    src/lumitron_host/
      (root modules)        wire client, config, lumitron_config, state, switch, rules, scene meta
      displays/             Display protocol + backends
        base.py             capabilities: power, standby, brightness, input, dim
        lg_webos.py         from webos.py
        ddcci.py            generic DDC/CI (Linux i2c-dev + Windows Dxva2 via monitorcontrol)
        profiles/*.toml     per-model quirks keyed by EDID (hp_omen_oled_27q.toml, ...)
        none.py             panel-only installs
      oslayer/              (not `platform/`: that would shadow the stdlib module)
        base.py             interfaces: sleep/shutdown + delay locks, lock, idle, display state, keep-awake,
                            mouse, autostart, paths, stop signals, LAN hints, audio/BT, dimming, capture
        null.py             "unsupported" implementations (unknown OS)
        linux/              logind, ScreenSaver lock, wayland_idle, evdev mouse, kde, bluetooth, audio,
                            /proc/net/arp, systemd unit
        windows/            Win32 adapters: WM_POWERBROADCAST, WTS session, GUID_CONSOLE_DISPLAY_STATE,
                            SetThreadExecutionState, GetLastInputInfo, Raw Input, HKCU Run, platformdirs,
                            Core Audio, hot corner, Magnification dimmer, mss screen worker
      ui/                   QML manager, HUD, popups (PySide6 runs on both OSes; qml6 default on Linux)
      updates.py, host_update.py  update polling/notices + host self-update backend
    tests/
    tools/                  lumitron_hw_roundtrip.py, import_report.py
  protocol/
    PROTOCOL.md             the wire contract, single source of truth
    fixtures/*.json         golden request/reply messages, tested by firmware sim AND host
  docs/                     roadmap, screenshots; later a README per audience: "I got a panel as a gift", "developing", hardware
  .github/workflows/
    ci.yml                  host unittest on ubuntu + windows; firmware desktop-sim tests; mpy-cross build check
    release.yml             on tag vX.Y.Z: build .mpy bundle + manifests, Windows installer, publish feed
```

Why a monorepo: the wire protocol is shared, so a change and both its sides land in one commit and one tag. The
firmware stays flat inside `firmware/` because that mirrors the board's filesystem.

## 3. Versioning

- One version for the whole repo; tag `vX.Y.Z` releases firmware and host together.
- A separate integer `proto` (protocol version) in PROTOCOL.md, reported by the panel in its state reply. Bump it only
  on breaking wire changes. Host supports `proto` N and N-1, so a panel and a PC that update at different times keep
  working until both have converged (at most one poll interval).
- Manifest carries `micropython` (pinned firmware version / .mpy ABI). A panel on a different MicroPython skips the
  update and shows it on the status LED rather than installing incompatible .mpy files.

## 4. Update feed (GitHub Pages, published by CI)

`release.yml` publishes a static site:

```
https://<owner>.github.io/lumitron/
  stable/firmware.json      {version, proto, micropython, files:[{path, sha256, size}]}
  stable/host.json          {version, proto, linux:{...}, windows:{url, sha256}}
  stable/fw/<version>/...   the compiled .mpy files
  beta/...                  same, for pre-release tags (vX.Y.Z-beta.N)
```

Why Pages rather than the Releases API: plain static files, no redirects (MicroPython's `requests` handles them
poorly), no API rate limit (60/h unauthenticated per IP), small JSON. Scale check: 4 panels + 4 PCs polling every
6 h is ~32 requests a day; Pages' soft limit is 100 GB/month.

Channels: your own panel and PC on `beta` (canary), gifted ones on `stable`. Promote by tagging stable after a
day or two on your desk.

## 5. Panel self-update (firmware)

The panel pulls directly, so it updates even when its PC is off or not running the companion.

1. `updater.py` runs ~2 min after boot, then every 6 h with random jitter, only when Wi-Fi is up. Install window:
   when idle/asleep (host sent `sleep`) or 03:00-05:00 local, never mid-interaction.
2. Fetch `<channel>/firmware.json` over HTTPS. Compare against local `/manifest.json`; download only changed files
   into `/staging/`, checking size and sha256 each. Abort cleanly on low heap or flash space.
3. Write `/staging/READY`, reboot. `boot.py` moves current files to `/prev/`, staged files into place, sets `/TRIAL`.
4. `main` clears `/TRIAL` after a health check (Wi-Fi up, first frame drawn, 60 s uptime). If the board resets while
   `/TRIAL` exists, `boot.py` restores `/prev/` and marks that version bad so it isn't retried.
5. Never touched by updates: `local_secrets.py`, `device.json`, `/prev/`. Updating `boot.py`/`updater.py` themselves is a
   special case (written last, after everything else verified).
6. Status LED: a distinct colour while downloading/applying; the state reply gains `version`, `channel`, `update`
   (idle/checking/staged/failed + reason) so the manager can show it.
7. Setting `auto_update: auto | notify | off` (per panel, set from the manager); manager also gets "Check now".

Integrity: HTTPS to our Pages domain plus per-file sha256. Manifest signing (ed25519) is optional later; MicroPython has
no built-in verifier, so not worth it at 4 devices.

Per-device data moves out of the code: `devices.py` keeps profile defaults; the unit's own profile, token and
channel live in `device.json`, written at provisioning. Gifted panels' chip IDs no longer need to be in the repo.

## 6. PC companion self-update

- Linux: install with `uv tool install "git+https://github.com/<owner>/lumitron#subdirectory=host"`. `host_update.py`
  (via `updates.py`) reads `host.json` daily; the tray/manager shows "Update available" and for a `uv tool` install,
  "Update now" runs `uv tool install --force "lumitron @ git+https://github.com/tjedwards/lumitron@<commit>#subdirectory=host"`,
  then restarts the service (a git checkout shows update instructions instead).
- Windows: CI builds a PyInstaller onedir app + Inno Setup installer, attached to the release and linked from
  `host.json`. App downloads, checks sha256, runs the installer silently, relaunches. Default: notify, install at next
  login; no silent mid-session restarts.

## 7. Displays

`Display` protocol with declared capabilities so the UI hides what a display can't do:

| Backend | Power/standby | Brightness | Input | Notes |
|---|---|---|---|---|
| `lg_webos` | yes | yes (OLED light) | yes | today's code, unchanged behaviour |
| `ddcci` generic | deferred (0xD6) | **VCP 0x10 (done)** | after probing (0x60) | stdlib i2c-dev on Linux, `monitorcontrol` (Dxva2) on Windows |
| HP OMEN OLED 27q | deferred | via `ddcci` + profile (**draft, unprobed**) | not yet | `profiles/hp_omen_oled_27q.toml`: generic brightness + conservative timing until probed |
| `none` | - | - | - | panel-only installs |

Auto-detect by EDID (manufacturer + model) and match a profile; fall back to generic. The OMEN profile needs hands-on
probing first (`ddcutil capabilities` on Linux, or `monitorcontrol` on Windows) to learn what it really exposes; OLED
monitors often limit DDC power control. Software dimming (overlay) stays as fallback where DDC brightness is missing.

### Probing a DDC/CI monitor (read-only), to replace a draft profile

On 2026-12-10 only the LG C6 was attached to the dev PC (HDMI-A-1, no DDC/CI), so the OMEN 27q profile is a draft.
To probe it:

1. Attach it directly: no KVM, and on DisplayPort without an MST hub if possible.
2. Run, all read-only:
   - `lumitron displays`: EDID identity, i2c bus, matched profile;
   - `ddcutil detect`;
   - `ddcutil capabilities --display N`;
   - `ddcutil getvcp 10 --display N`, repeated a few times;
   - `ddcutil getvcp 60 --display N`.
   - Windows: `lumitron displays`, then e.g. ClickMonitorDDC or `monitorcontrol`'s CLI in read mode.
3. Repeat `getvcp 10` with HDR on, and right after waking from DPMS. OLEDs often NACK, or answer `0/0`, there.
4. Record in the profile:
   - the exact EDID `0xFC` name for `[match] model`;
   - the 0x10 range, if the reported max is not 100;
   - any input values (0x60) that read back reliably;
   - timing, if retries were needed.
   Redact serial numbers.
5. Writes (`setvcp`) only after the owner agrees, one code at a time: 0x10 first. Never probe vendor codes
   0xE0-0xFF on an OLED. Then drop `draft = true`.

## 8. Windows port, by Linux module

| Linux today | Windows replacement |
|---|---|
| logind PrepareForSleep (daemon.py) | `RegisterSuspendResumeNotification` / WM_POWERBROADCAST on a hidden window |
| wayland_idle.py | `GetLastInputInfo` poll |
| mouse.py (evdev) | Raw Input (`RegisterRawInputDevices`) or pynput |
| kde.py, corner_popup.qml | tray icon + flyout window (same QML) |
| screen.py / screen_worker.py capture | `mss` or DXGI duplication (dxcam) |
| bluetooth.py | WinRT Bluetooth APIs or drop if Linux-only feature |
| lumitron.service (systemd) | Task Scheduler at logon (installer sets it up) |

Do the `oslayer/` split on Linux first with no behaviour change, keep tests green, then add `windows/`.
Done in wave B (`host/src/lumitron_host/oslayer/`): the Linux modules moved behind the interfaces. Section 0
wins over this table: autostart is `HKCU\...\Run`, not Task Scheduler.

Wave D (`oslayer/windows/`, ctypes, no pywin32):
- One hidden top-level window on its own thread (`msgwindow.py`) serves `WM_POWERBROADCAST`
  (`RegisterSuspendResumeNotification`, so Modern Standby entry/exit arrives as `PBT_APMSUSPEND` / resume),
  `WM_QUERYENDSESSION` / `WM_ENDSESSION`, WTS lock/unlock and `GUID_CONSOLE_DISPLAY_STATE`. Suspend and
  session-end handlers block the window procedure (bounded) while the daemon acts, pumping cross-thread calls.
- No lifetime delay locks: `ShutdownBlockReasonCreate` is held only during `WM_QUERYENDSESSION`.
  `ENDSESSION_CLOSEAPP` (the installer closing us) stops the daemon without "shutdown" side effects.
- Display off/on blanks/restores the panel (reason `display`), apart from the idle monitor (`GetLastInputInfo`).
- Keep-awake `SetThreadExecutionState` on the window thread; toasts with an "Update now" button
  (`windows-toasts`, AUMID `Lumitron.App`) or the tray balloon; `HKCU\...\Run`; `GetIpNetTable`; window
  raise by caption + owning PID; capture adapter (`mss`, per-monitor DPI v2).
- The app (`desktop_app.py`, `Lumitron.exe`): tray + daemon thread; quits whenever the daemon stops (tray
  Quit, "Update now", session end) and exits hard so the installer's mutex wait ends with the process.
- Mouse scene: Raw Input on the hidden window (`rawmouse.py`); the UDP half is shared with Linux
  (`oslayer/pointer_udp.py`).
- Screen mirror: `oslayer/windows/screen_worker.py` runs the shared `MirrorCore` (`screen_worker.py`) over GDI grabs
  (`mss`) of the box's neighbourhood on the primary monitor (a whole 4K grab is ~70 ms); `Lumitron.exe
  --screen-worker` when frozen; numpy is a Windows dependency. Large boxes drop to ~15 fps: DXGI desktop duplication
  would lift that. Single (primary) monitor only.
- Both stream only to the paired panel (device id verified by the controller): the mouse and screen scenes' `BPONG`
  replies carry no device id, so discovery alone also reached other PCs' panels.
- Implemented in `oslayer/windows/`: hot-corner flyout (`hotcorner.py`, `ui/inproc_hud.py`, `dimmer.py`) and audio outputs (`audio.py`); Bluetooth stays hidden.

## 9. Provisioning a gifted panel

`tools/provision.py` over USB: flash the pinned MicroPython, upload the current stable bundle, write `device.json`
(profile, fresh token, channel) and `local_secrets.py` (recipient's Wi-Fi). Later nicety: the host app offers "Set
up panel" over USB serial so recipients can change Wi-Fi themselves without a REPL.

## 10. Later feature: send a picture to friends (researched 2026-12-09, not scheduled)

Recommendation: a **Cloudflare Worker + D1 "mailbox"**. The owner holds the account, and it is deployed from `relay/` by
GitHub Actions. Panels poll it over HTTPS every 30-120 s, adaptively, using the same TLS client as OTA. There is no
long-lived socket competing with animation for internal RAM. Free tier: 100k requests/day, against ~11.5k for 4 panels
polling every 30 s. Don't use KV: its 1000 writes/list operations a day would run out.
Runner-up: ntfy.sh with the same encrypted envelope. It needs no backend, but there is no server-side allowlist,
messages are cached for only 12 h, and each message is capped at 4 KB.
Rejected:
- MQTT brokers: always-on TLS RAM cost; HiveMQ Serverless has no per-topic ACLs.
- GitHub as transport: a PAT on every device.
- Telegram: one consumer per bot.
- Supabase: pauses idle free projects.
- PC-only VPNs: don't work when the PC is off.
- Tailscale on the panel itself: only through MicroLink, community C code for ESP-IDF. That means our own MicroPython build,
  OTA updates becoming full firmware images, tight RAM, and still no offline delivery.
- Headscale: a server we'd have to run.

Tailscale on PCs only (free Personal plan, 6 users) is still a possible extra for remote support of gifted panels.

- Worker API: `POST /msg` (bearer token, recipient's allowlist must contain the sender), `GET /inbox?after=`, `POST /ack`,
  `POST|DELETE /pair`. Messages expire after 7 days; per-sender rate limit.
- Identity: random `device_id` + API token per panel (the Worker stores the hash), provisioned over the LAN protocol.
- Pairing: the PC companion makes an invite QR/link (128-bit secret, short expiry) shared out-of-band. Each pair derives
  its own key `K_ab`. Use per-pair keys, never a group key, so one leaked panel compromises only its own pairs.
  `friends.json` is kept on the panel and edited from the companion app.
- Crypto: end-to-end, encrypt-then-MAC (AES-CTR via `cryptolib` + HMAC-SHA256). The Worker sees only ciphertext.
  Replay protection: NTP timestamp window + nonce cache. Verify `MODE_CTR` is in the ESP32 build.
- Payload: header + 16-colour palette, 4 bpp, RLE per frame (a 21x32 frame is ≤336 B); max 8 KB / 16 frames. The
  sender renders at the recipient's profile (published by the Worker); optional exact /2 downscale from 21x32.
- Senders: the PC companion (pixel editor, photo downscale, friend picker), and a phone page on GitHub Pages that
  encrypts in the browser. The panel itself only re-sends canned or recent pictures.
- Receiving: a notification scene plays, then a badge; do-not-disturb hours (messages queue); per-friend mute; last ~10
  pictures kept in flash.
- Repo: `protocol/` (spec + shared test vectors), `firmware/mailbox.py`, `host/` (pairing/sender UI), `relay/`
  (Worker + D1), `web/` (Pages sender).
- Risks:
  - TLS internal-RAM headroom while animating: measure first, and pause animation during polls if needed.
  - Cloudflare terms could change: the Worker is small and portable.
  - Keys sit in phone-browser localStorage.

### 10a. Simpler first step: share codes (no server, no keys)

The picture travels inside a short text code or QR code that friends send each other through any private messenger.
The recipient's PC app decodes it and pushes it to the panel over the existing LAN protocol. The chat app is the
trusted channel, so no Worker, pairing, allowlist or encryption is needed.

- Payload: the same binary format as the mailbox plaintext: header (ver, w, h, frames, fmt, delay_ms), 16-colour
  palette (or the id of a built-in palette, saving 48 B), 4 bpp indices, deflate-compressed, base64url.
- Form: a link `https://<owner>.github.io/lumitron/p#1.<data>`. The fragment never reaches a server. The link opens a
  Pages preview for anyone, the PC app registers the link handler, and it also accepts a pasted code. The code is
  versioned (`1.`) so the format can evolve.
- Sizes (base64url, before and after deflate):

  | | raw 4bpp + palette | typical pixel art after deflate | QR (byte mode, ECC L) |
  |---|---|---|---|
  | 11x16, 1 frame | ~180 chars | ~60-130 chars | version 3-5 |
  | 21x32, 1 frame | ~510 chars | ~150-350 chars | version 6-10 |
  | 21x32, 16 frames | ~7.2k chars | ~1-3k chars | too big; use the link |

- Ways in: paste the code or link into the app; click the link; drop a QR screenshot onto the app (decode with
  zxing-cpp); or drop a plain PNG/GIF, which the app quantizes. Send images as files, not photos, because WhatsApp
  and similar apps re-encode photos as JPEG.
- Limits: the recipient pastes it, so their PC app must be running. A phone can preview the link but can't push it to
  the panel (an HTTPS page can't reach a LAN panel), so no picture arrives while the PC is off. That gap is the only
  reason to add the mailbox later.
- Decoding happens on the PC (and in JS on the Pages preview); the panel needs no new code beyond a "show picture"
  command and the notification scene.
