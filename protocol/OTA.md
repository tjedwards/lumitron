# Lumitron panel OTA updates

How a panel updates its own firmware files from the update feed, and how it gets back to a working state when an
update is bad. This file is the contract for three parties: the panel (`firmware/`), the release pipeline that
publishes the feed, and the PC companion that shows update status. `docs/roadmap.md` section 0 ("OTA") is the
design brief; where this file is more specific, this file wins.

Scope: the panel's MicroPython application files only. The MicroPython firmware image itself (the `.bin`) is never
updated over the air; it is pinned per release and flashed over USB (provisioning, wave D).

## 1. Overview

```
 feed (GitHub Pages, static)                       panel flash (LittleFS, 2 MiB)
 <feed_url>/<channel>/firmware.json   ---------->  /boot.py  /main.py  /slotboot.py  /ota_key.json   frozen layer
 <feed_url>/<channel>/fw/<version>/<file>.mpy      /slot.json                                        slot pointer
                                                   /slot_a/  /slot_b/                                app slots
                                                   /device.json  /local_secrets.py  /lumitron.json  per-device
```

- Two app slots. The running app lives in the **active** slot; an update installs into the other one, which is
  emptied first, then the pointer flips. The previous slot stays on flash as the rollback target.
- A new slot boots **on trial**. It must pass a health check within a few boots, else the frozen layer flips back.
- The **frozen layer** (`boot.py`, `main.py`, `slotboot.py`, `ota_key.json`) is never written over the air. It is
  installed over USB and changes only with a USB re-provision. Everything that can be wrong after an update
  (including the updater itself) is inside a slot and rolls back with it.
- The manifest is **Ed25519-signed**. The public key is in the frozen layer. A panel installs only files whose
  size and sha256 match a manifest whose signature checks out, so neither the feed host nor the network can push
  code (see section 10 on TLS).

## 2. Flash layout

| path | owner | written by |
|---|---|---|
| `/boot.py` | frozen layer | USB only. Picks the slot, puts it on `sys.path`, BOOT-button recovery |
| `/main.py` | frozen layer | USB only (from `firmware/slot_main.py`). Trial bookkeeping, watchdog, runs the app, resets on a crash |
| `/slotboot.py` | frozen layer | USB only. The logic behind both (one importable module, testable on the desktop) |
| `/ota_key.json` | frozen layer | USB only. `{"ed25519": "<64 hex>", "name": "release"}`; `"name": "dev"` on dev boards |
| `/slot.json` | frozen layer + updater | atomically (`.tmp` + `os.rename`), see section 3 |
| `/slot_a/`, `/slot_b/` | updater | an app bundle + its `manifest.json` (the signed feed bytes, written last) |
| `/device.json`, `/local_secrets.py`, `/lumitron.json` | per device | provisioning / the PC config push. Never touched by an update |

Rules:

- A slot holds only the files its manifest lists plus `manifest.json`. It is emptied before an install, so a
  stray `.py` can never shadow a `.mpy` (MicroPython imports `x.py` before `x.mpy`).
- A slot is **complete** only when its `manifest.json` exists and parses (the feed envelope of section 4.2 with a
  manifest that has `version` and `entry`); `manifest.json` is written last and deleted first.
- The app's working directory stays `/`, so `lumitron.json` and `local_secrets.py` resolve at the root.
  `devices.DEVICE_JSON` is already absolute.
- Slot file names: `^[a-z0-9_]{1,40}\.(mpy|py|json)$`, flat (no directories). The names in `RESERVED`
  (`tools/ota_manifest.py`: the frozen files, `slot.json`, `manifest.json`, per-device files) are refused.
- Budget: one slot is ~480 KB on flash (`tools/bundle.py --size`, 0.5.1-beta.9: 46 files, block-rounded, 23.4% of
  the 2 MiB filesystem), so two slots plus the frozen layer use about half of it. `bundle.py` keeps one bundle under
  30%.

## 3. `slot.json`

```json
{"active": "a", "prev": "b", "trials_left": 2, "bad": ["0.4.1"], "event": null, "hold": false}
```

| key | type | meaning |
|---|---|---|
| `active` | `"a"` / `"b"` | slot that `boot.py` puts on `sys.path` |
| `prev` | `"a"` / `"b"` / null | rollback target: the slot that was active before the last install (null after a rollback or a recovery, or on a fresh board) |
| `trials_left` | int / null | null = **committed**. An int = the active slot is on trial with this many boots left. Only meaningful with a complete `prev`; without one it is reset to null (a trial can't end any other way) |
| `bad` | [str] | versions that failed a trial, oldest first, **capped at 8** (the oldest drops). Never auto-installed again |
| `event` | object / null | last thing the frozen layer did that the user should see: `{"kind": "rolled_back", "version": "0.4.1"}`, `{"kind": "recovery"}`. Shown by the app (state reply + LED) until the next successful install or `update dismiss` |
| `hold` | bool | set by BOOT-button recovery: no automatic installs until a manual "Check now" (`update install`) clears it (even when there's nothing newer) |

Written only via `slotboot.write_state()`: JSON to `/slot.json.tmp`, then `os.rename` over `/slot.json`
(atomic on LittleFS: after a power cut the file is either the old or the new version, never torn).

Writers use `os.rename` onto the existing file, never `os.remove` + `os.rename` (that would open a window with no
`slot.json`). A missing or unreadable `slot.json` is not fatal: `boot.py` uses the complete slot with the higher
version as a committed `active`, and with no complete slot falls back to the root (a legacy, pre-OTA install:
`main.py` then runs `lumitron_coord` from `/` with no ABI check, and the updater reports `disabled: no slot`).

## 4. The manifest: `firmware.json`

### 4.1 Feed URLs

```
<feed_url>/<channel>/firmware.json              signed manifest (this section)
<feed_url>/<channel>/<files_base><path>         each file, e.g. .../beta/fw/0.4.1/lumitron_coord.mpy
```

`feed_url` defaults to `https://tjedwards.github.io/lumitron` (overridable in `device.json`, section 7); `channel`
is `stable` or `beta`. Plain static files, no redirects, no compression (the panel sends
`Accept-Encoding: identity`).

### 4.2 File format

`firmware.json` is exactly these bytes (trailing `\r`/`\n` are ignored):

```
{"manifest":<M>,"sig":"<128 lowercase hex chars>"}
```

- `<M>` is the **canonical manifest bytes**: the manifest object serialized with sorted keys, no whitespace, ASCII
  only (Python: `json.dumps(m, sort_keys=True, separators=(",", ":"), ensure_ascii=True)`).
- `sig` is the 64-byte Ed25519 signature (RFC 8032, pure Ed25519, no prehash, no context) of `<M>`, as exactly 128
  **lowercase** hex characters.
- The panel does **not** re-serialize JSON (MicroPython can't reproduce canonical JSON). It slices `<M>` out of the
  raw bytes: the file must start with `{"manifest":` and end with `,"sig":"<hex>"}`. Anything else is rejected.
  The whole file is still valid JSON, so other tools can read it normally.
- Size cap: 16 KB.

Reference implementation: `firmware/tools/ota_manifest.py` (`canonical`, `signed_feed`, `split_feed`, `parse_feed`,
`check_manifest`). The release pipeline should import it rather than re-implement the format.

### 4.3 Manifest fields (schema 1)

```json
{
  "schema": 1,
  "product": "lumitron-panel",
  "version": "0.4.1",
  "channel": "beta",
  "proto": 1,
  "mpy": 11014,
  "micropython": {"version": "1.29.0", "build": "ESP32_GENERIC_S3", "sha256": "<sha256 of the pinned .bin>"},
  "min_boot": 1,
  "entry": "lumitron_coord",
  "files_base": "fw/0.4.1/",
  "files": [{"path": "devices.mpy", "sha256": "<64 hex>", "size": 6143}, "..."],
  "created": "2026-12-10T12:00:00Z",
  "notes": "optional, short"
}
```

| field | panel check |
|---|---|
| `schema` | must be 1. A later schema is a new major format: old panels refuse it (status `failed`, reason `schema`) |
| `product` | must be `lumitron-panel` (a host manifest signed with the same key can't be replayed as firmware) |
| `version` | `X.Y.Z` or `X.Y.Z-beta.N`. Installed only if newer than the running version (no OTA downgrade) and not in `bad` |
| `channel` | `stable` or `beta`, and must equal the panel's channel (a beta manifest can't be served on the stable path) |
| `proto` | informational on the panel (the host's skew rule handles it; reported in state) |
| `mpy` | must equal the panel's `sys.implementation._mpy` (11014 = v6.3 bytecode + xtensawin), else `failed: abi` |
| `micropython.version`, `.build` | must equal the panel's `".".join(str(x) for x in sys.implementation.version[:3])` (`"1.29.0"`; the tuple is `(1, 29, 0, '')`) and `sys.implementation._build` (`"ESP32_GENERIC_S3"`), else `failed: abi`. `.sha256` (64 lowercase hex) identifies the pinned `.bin` for provisioning; `"unpinned"` only in dev builds. The panel doesn't hash its own app partition |
| `min_boot` | must be `<=` the frozen layer's `slotboot.BOOT_VERSION` (1 today), else `failed: boot layer too old` (needs USB) |
| `entry` | `^[a-z0-9_]{1,40}$`, the module whose `main()` the frozen `main.py` runs; `<entry>.mpy` (or `.py`) must be in `files` |
| `files_base` | `^([a-z0-9._-]+/)*$`: relative, ends with `/`, no `..` segment. Files are at `<channel dir>/<files_base><path>` |
| `files` | 1..64 entries, unique paths matching section 2, `size` an int 0..262144 (not a bool), lowercase hex sha256 |
| `created` (optional, ISO 8601 UTC), `notes` (optional, <= 200 chars) | informational, not sent to the PC |

Unknown keys are ignored (additive changes stay schema 1). The manifest is signed as a whole, so every field above
is authenticated.

### 4.4 Keys

- **Production:** one Ed25519 key pair. The private seed lives only in the release pipeline's secret store (wave C2
  decides where); its public key goes into `/ota_key.json` at provisioning. Rotating it means re-provisioning
  every panel over USB, so keep it safe and offline-backed-up.
- **Dev:** `tools/ota_dev.py keygen` makes a throwaway seed in `~/.config/lumitron/ota_dev_key` (outside the repo,
  never committed). Dev boards carry its public key with `"name": "dev"`; the state reply reports the key name so a
  dev-keyed panel is visible.
- No key file = no updates (status `disabled`, reason `no key`); the app still runs.

### 4.5 Release pipeline contract (for wave C2)

- **Single source of truth** for pinned values: `firmware/tools/bundle.py`: `OTA_MODULES` (the slot's files, each
  compiled to `<name>.mpy`), `OTA_ENTRY`, `MICROPYTHON` (`version`, `build`, `mpy`, `sha256`; the pipeline pins the
  real `.bin` sha256 there), `PROTO` (read from `lumitron_control.py`). `min_boot` = 1 until the frozen layer
  changes. Build the manifest with `tools/ota_manifest.py` `build_manifest` + `signed_feed`; never hand-write JSON.
- **Compiler:** `mpy-cross` matching `MICROPYTHON["version"]` (`pip install 'mpy-cross==1.29.*'`), `-march=xtensawin`,
  no other flags, one `.mpy` per module. `coord_main.py` is not in a slot.
- **Versions:** tag `vX.Y.Z-beta.N` publishes `beta/` only. Tag `vX.Y.Z` publishes `stable/` **and** a second
  manifest signed with `"channel": "beta"` to `beta/`, so canary panels on `X.Y.Z-beta.N` move to `X.Y.Z` (the
  release sorts after its betas).
- **Retention:** keep the previous release's `fw/<version>/` directory published for at least one release, so a
  panel mid-download doesn't 404. `firmware.json` is replaced last, after its files are live.
- **Key:** the signing secret is the 32-byte Ed25519 seed as 64 lowercase hex chars. `ota_manifest.public_key(seed)`
  gives the 32-byte public key for `ota_key.json` (`{"ed25519": "<64 hex>", "name": "release"}`). Whether
  `host.json` reuses the same envelope and key is C2's call; if it does, it needs its own `product` value.

## 5. Frozen layer

### 5.1 Why `boot.py` + `main.py`, not `boot.py` alone

MicroPython runs `/boot.py` on **every** start, including the soft reset that `mpremote` does in raw-REPL mode, but
runs `/main.py` only in normal (friendly REPL) mode. If `boot.py` ran the app, an `mpremote` session could never
reach a prompt, and every raw-REPL soft reset would consume a trial and arm the watchdog under the user's feet. So:

- `boot.py` (always): choose the slot, put it first on `sys.path`, apply a due rollback, BOOT-button recovery.
  Cheap and side-effect free except for a rollback/recovery write.
- `main.py` (normal starts only): trial bookkeeping, the watchdog, the ABI check, run the app inside
  `try/except BaseException`.

Both are 3-line shims over `slotboot.py` (~390 lines, ~260 non-blank, non-comment). Together they are the "frozen boot.py" of the
roadmap (which guessed ~50 lines; the crash-loop guard, the BOOT window and the LED account for the rest).

### 5.2 `boot.py` (`slotboot.boot()`)

```
state = read slot.json (or reconstruct, section 3); none -> legacy root install, return
if BOOT pressed for 100 ms within the 1500 ms window (status LED dim blue):   # section 8
    if prev is complete: active, prev = prev, null      # the newer slot is not marked bad
    trials_left = null; hold = true; event = {"kind": "recovery"}; write
if prev is complete and (active is incomplete or trials_left <= 0):           # trial used up -> roll back
    bad += [version of active] (cap 8); active, prev = prev, null; trials_left = null
    event = {"kind": "rolled_back", "version": ...}; write
elif trials_left is an int and prev isn't complete:
    trials_left = null; write                           # nothing to roll back to
sys.path.insert(0, "/slot_<active>")
```

### 5.3 `main.py` (`slotboot.run()`)

```
if active slot's manifest.mpy != sys.implementation._mpy:          # MicroPython was reflashed under it
    if prev's mpy matches: active, prev = prev, null; event = {"kind": "abi"}; write; machine.reset()
    else: status LED violet, return to the REPL (no reset loop; USB recovery works)
if trials_left is an int:
    trials_left = max(0, trials_left - 1); write                   # BEFORE running: a hang/crash uses up a boot
    wdt = machine.WDT(timeout=60 s)                                # the app feeds it (slotboot.feed())
t0 = ticks
try:
    import <entry>; <entry>.main()
except KeyboardInterrupt:          # Ctrl-C / mpremote: stay at the REPL, never reset
    disarm the watchdog; return
except BaseException:
    print the traceback
    early = uptime < 300 s; crashes = (RTC crash counter + 1) if early else 0
    if early and committed and prev is complete:                   # a committed slot crash-looping at boot
        trials_left = 2; write                                     # -> back on probation: rolls back after 2 more
    elif early and prev isn't complete and crashes >= 3:           # nothing to roll back to
        status LED red, return to the REPL                         # stop resetting: USB recovery
    save crashes in RTC memory; sleep 3 s (Ctrl-C still reaches the REPL); machine.reset()
disarm the watchdog                                                # the app returned (it catches Ctrl-C itself)
```

- **Watchdog:** `machine.WDT` can't be stopped on the ESP32, but re-creating it re-configures the timeout
  (measured, section 9). "Disarm" = re-create with `timeout=0x7fffffff` (24.8 days); `slotboot.feed()` **keeps
  feeding** whatever watchdog exists for the rest of the boot, so a panel that stays up for a month after an update
  isn't reset. The coordinator feeds it every 1 s from its housekeeping task and at each step of `boot()` (Wi-Fi
  connect, NTP), before housekeeping starts. 60 s covers a blocking DNS lookup (~20 s worst seen) with margin; a
  hung asyncio loop on trial resets the board within 60 s.
- **Crash-loop guard:** a boot crash (< 5 min after start) increments a counter in RTC memory (kept across
  `machine.reset()`, cleared by a power cut, no flash wear; shared JSON with the coordinator's resume state). The app
  clears it once healthy (`slotboot.healthy()`). Three boot crashes with nothing to roll back to stop at the REPL
  with the status LED red, instead of re-enumerating USB forever. Every crash reset waits 3 s first, so an
  `mpremote` Ctrl-C always lands.
- `machine.reset()` is a hard reset, so the next boot starts from a clean heap.

### 5.4 Trial and commit

- After an install: `trials_left = 3` (three boots). A power cut during a trial costs one boot.
- The app (the updater's 1 s tick) calls `slotboot.commit()` once **healthy**: first frame presented, 60 s
  uptime, no scene error and not idling dark (a selected scene that crashes keeps the trial open), Wi-Fi connected
  at least once (when Wi-Fi is configured), `ota_ed25519` imports, and the key and the slot manifest load. The next
  update must be possible from this version, so the updater proves itself before committing. Commit writes
  `trials_left = null` and stretches the watchdog. A healthy committed slot writes nothing at boot (no flash wear).
- A trial still unhealthy after 15 minutes resets the board on purpose, to use up a boot: a version that breaks Wi-Fi
  or a scene must not commit. (Cost: a router outage during a trial can roll back a good version. It's in `bad` then,
  but a manual `update install` may retry a bad version, which clears it from `bad`.)
- If `updater` itself fails to import, the coordinator restarts the board 90 s into a trial (nothing else could
  commit or roll back).
- No update checks run while on trial.

### 5.5 Frozen layer size

The roadmap estimated ~50 lines for the frozen layer; `slotboot.py` is ~390 lines (~260 non-blank, non-comment lines) plus the 3-line `boot.py` and `slot_main.py` shims. Because the frozen layer is never updated over the air, every line there trades flash-update agility for recovery reliability.

**Must stay frozen** (must execute before any slot imports, or when the active slot is broken, missing, or ABI-incompatible):

- **Slot selection and `sys.path` setup** (`boot()`, `slot_dir()`, `slot_manifest()`, `manifest_of()`, `_clean()`, `write_state()`): runs before the app imports; must detect an incomplete active slot (missing/torn `manifest.json`) and switch before importing.
- **Rollback on failed trial** (`rollback()`, trial exhaustion in `boot()`, trial decrement in `run()`): the slot under test may crash or hang before reaching any slot code, so trial counting and rollback cannot live inside the slot.
- **Watchdog arming** (`machine.WDT` arm in `run()`, `feed()`, `disarm()`, `commit()`): a hanging update never runs slot commit code, so the frozen layer must arm the 60 s WDT before importing `<entry>` and stretch it on commit or Ctrl-C.
- **Crash-loop stop** (`_crashes()`, `healthy()`, early-crash probation and REPL halt in `run()`): catches `BaseException` around `__import__(entry).main()` so a broken slot with no rollback target stops at the REPL instead of reboot-looping and blocking USB recovery.
- **ABI check** (`m.get("mpy") != MPY` in `run()`): an incompatible `.mpy` fails at import time; checking before import lets the frozen layer roll back to a matching `prev` or halt cleanly at the REPL.
- **BOOT-button recovery** (`_boot_window()`, `button` branch in `boot()`): hardware escape hatch for a slot that boots without crashing yet misbehaves; must run before the app starts so a broken app cannot block recovery.

**Could theoretically move or be trimmed** (with risks):

- **Status LED helper (`_led()`, ~15 lines + 4 calls):** drives the WS2812 pixel via `machine.bitstream` using pin/order from `device.json`. *Risk:* all four callers run when no slot is active (the 1.5 s BOOT window, recovery confirmation, fatal ABI mismatch, and fatal crash-loop stop). Moving it into the slot means losing those visual cues completely—users would not see when to press BOOT, or why a halted board is dark. Only dropping the `device.json` lookup (hardcoding pin 21/`rgb`) would save ~6 lines, at the cost of breaking non-standard boards.
- **Version sorting (`_vkey()`, ~9 lines) and state reconstruction (`load_state()` fallback, ~12 lines):** rebuilds `slot.json` from the slots' `manifest.json` files when `slot.json` is missing or corrupt, picking the higher version. *Risk:* reconstruction itself cannot move into a slot because `slot.json` is read before `sys.path` is set. Dropping `_vkey()` (picking `"a"` then `"b"` when `slot.json` is lost) saves ~9 lines, with the minor risk of booting the older slot after `slot.json` corruption until the next OTA check.
- **Committed-slot probation (`PROBATION` branch, ~4 lines) and `_fallback()` other-slot scan (~7 lines):** recovers a committed slot that starts crash-looping later or loses its manifest. *Risk:* cannot live in the slot; dropping them saves ~11 lines at the cost of losing late-corruption rollback.
- **Desktop testability shims (`ticks_ms`/`ticks_diff` fallback, `machine is None` guards, `button=None`, ~25 lines):** do not move into the slot; removing them would forfeit desktop simulation in `test_ota_sim.py`, which is the main safety net for frozen code.

**Recommendation:** keep `slotboot.py` as-is and move nothing into the slot. The ~50-line roadmap guess predated the raw-REPL `boot.py`/`main.py` split, the post-boot GPIO0 window, the ABI check, and the crash-loop guard. The only low-risk trim (`_vkey()`, ~9 lines) is not worth a frozen-layer bump (`BOOT_VERSION = 2`) and USB re-provision on its own; revisit only if a future USB re-provision already changes `slotboot.py`.

## 6. The updater (`updater.py`, in the slot)

`updater.py` and `ota_ed25519.py` are ordinary bundle modules: a broken updater rolls back with the app that
shipped it.

### 6.1 When it runs

- **Daily check** (`auto_update` = `auto` or `notify`): once a day at a random minute between 03:00 and 04:30 local
  (`lumitron_time.local_time`), first possible ~2 min after boot. Because a panel inside a PC is usually off at
  night, the daily check also runs (check only) when the PC companion reports `away: true` with Wi-Fi up: at most
  one such attempt a day, and none once a check (scheduled or manual) has succeeded that day. It also refreshes a
  stale `available` (a held or `bad` version), so a newer fix is still found. It is tracked apart from the night
  window, so a failed check in one never skips the other. With `notify`
  it checks and reports `available` so the PC companion can notify the user, and never installs automatically. With
  `off` nothing runs automatically.
- **Away auto-install** (`auto_update` = `auto`): installs when on `main` power **and** the PC companion reports
  `away: true` (screen locked or user idle >= N minutes, default 10, sent on the periodic `state` poll; treated as
  stale by the panel after 5 minutes without a report). When the host reports nothing (or the report is stale), the
  03:00-05:00 local window acts as the fallback. Whenever an update is already `available` and `away` + `main` hold
  (respecting `hold` and `bad`), the updater starts an install—at most **one** automatic install attempt per version
  per day.
- **Manual "Check now" / "Update now"**: the UDP or TCP `update` command (section 11): `check` (fetch + verify +
  report) or `install` (check, then install if newer). Manual skips the away/time window and the
  `notify`/`off`/`hold` settings, not the safety gates (`time_valid`, `rail == "main"`, signature, ABI, `min_boot`,
  space). The one exception: an `install` with `usb_ok: true` skips the rail gate (section 6.2).

### 6.2 Gates

Checked before every install (a check alone needs only Wi-Fi):

1. `time_valid()` (NTP set), reason `no time`; a manual `update check` doesn't need it;
2. power rail == `main`, never `usb` (reason `rail usb`; brownout risk on USB standby power while writing flash with
   Wi-Fi on). Re-checked (`power.poll()`) before every file and before the flip: the PC may sleep mid-download.
   **Override:** a manual `install` with `usb_ok: true` skips this gate (and the re-checks) for that one install.
   The PC app sends it only after the user confirms "Update on USB power" and is warned to keep the PC on and
   awake: a user clicking in the app means the PC is running, so the USB header gives full (not standby) power and
   the LEDs are blank while installing. A power cut mid-install leaves the active slot untouched (section 6.3).
   Automatic installs never use it;
3. for automatic installs only: host reports `away: true` within the last 5 min, **or** (when no fresh away report
   exists) local time is inside 03:00-05:00. Blocked with `user present` when the host freshly reports `away: false`,
   or `outside window` when no fresh report exists outside 03:00-05:00;
4. not on trial, a key present, Wi-Fi up; after emptying the target slot, free flash >= the files and the
   manifest rounded up to 4 KB blocks + 64 KB for LittleFS metadata and the `.tmp` files;
5. manifest checks (section 4.3): newer, not bad (unless manual), channel, ABI, `min_boot`.

**No-change releases:** a newer, verified, ABI-compatible manifest whose `entry` and file list (path, size and
`sha256` of every file) equal the active slot's manifest is not installed: the check reports `state: idle`,
`available: null`. Instead the panel takes its version tag: it writes the verified signed manifest over the
active slot's `manifest.json` (temp file + rename) and reports the new `version` at once, with no download, slot
flip or restart. Like every flash write this is skipped on the USB rail (the panel keeps its old `version` until a
check on main power). The next release that changes a file installs normally.

When a gate blocks an install after a newer verified version is found, `update.state` stays `available`, `available`
holds the version, and `reason` holds the machine-readable gate name (`rail usb`, `no time`, `user present`,
`outside window`, `bad version`) so the host can display human-readable text.

### 6.3 Install

1. **Quiesce:** the coordinator fades out the scene, unloads it (frees its heap), **blanks the LEDs** and shows the
   status LED `updating` (blue). UDP control stays up (the PC sees `update.state`). Commands that start scenes
   (`play`, `show_picture`, `reload`) are accepted but take effect when maintenance ends.
2. `gc.collect()`, then fetch `firmware.json` over TLS (reads capped at 16 KB), split, **verify the signature**
   (~1.5 s, in slices of <= 40 ms that yield to asyncio, so UDP replies stay inside the PC's 0.4 s timeout), parse,
   run the section 4.3 checks. Any failure: status `failed`, resume the scene.
   Every HTTP request: `Accept-Encoding: identity`, a 15 s socket timeout on connect and each read, status 200 only
   (no redirects), closed in `finally`.
3. Empty the target slot (the non-active one): delete `manifest.json` first, then every file.
4. For each file in the manifest: if the active slot's manifest has the same path, size and sha256, **copy it
   locally** (hashing while copying); else **download** it. `gc.collect()` before each TLS connection; stream in
   **1 KB chunks** into the slot, hashing as it goes, yielding to asyncio between chunks. Size or hash mismatch,
   a short read or any error: empty the target slot, status `failed: <reason>`, resume.
5. Write `<target>/manifest.json` (the raw signed feed bytes) via `.tmp` + rename. The slot is now complete.
6. Flip `slot.json`: `active = target`, `prev = old active`, `trials_left = 3`, `event = null`, `hold = false`.
7. `machine.reset()`.

`update.progress = [files done, files total]` while downloading.

### 6.4 Power loss at each step

| power lost during | next boot |
|---|---|
| 1-4 (quiesce, fetch, wipe, download) | `slot.json` unchanged: old slot boots. The incomplete target has no `manifest.json`; the next install empties it |
| 5 (manifest write) | `.tmp` + rename: complete or not, as above |
| 6 (flip) | atomic rename: old pointer (old slot, as above) or new pointer (trial starts) |
| a trial boot's decrement | atomic: old or new count; worst case one extra trial boot |
| commit | atomic: still on trial; the next boot decrements and commits again |
| rollback write in `boot.py` | atomic: rolls back on the next boot instead |
| any time, `slot.json.tmp` left behind | ignored; overwritten by the next write |

## 7. `device.json` fields

Added to the per-device file (`devices.py` sanitizes them; bad values fall back to the default, logged):

| key | type | default | meaning |
|---|---|---|---|
| `channel` | `"stable"` / `"beta"` | `"stable"` | feed channel |
| `auto_update` | `"auto"` / `"notify"` / `"off"` | `"auto"` | section 6.1 |
| `feed_url` | str | `"https://tjedwards.github.io/lumitron"` | feed base (no trailing `/`) |
| `dev_feed` | bool | `false` | allows `http://` in `feed_url` (a local dev feed). Signature checks stay on |
| `wifi` | `{"ssid": str, "password": str}` | fallback `local_secrets.py` | SSID 1..32 UTF-8 bytes; password `""` (open) or 8..64 UTF-8 bytes. Password is never reported in `state` or logged |
| `tz` | `{"offset_hours": number, "us_dst": bool}` | fallback `local_secrets.py` (`-6`, `true`) | standard-time UTC offset (-12..14 in 0.25 h steps) and US DST flag |
| `control_token` | str | fallback `local_secrets.py` (`""`) | 16..64 chars of `[A-Za-z0-9_-]` for LAN auth (`PROTOCOL.md`). Never reported in `state` or logged |

`feed_url` must start with `https://`, or with `http://` when `dev_feed` is true; otherwise updates are disabled
(`failed: insecure feed`).

## 8. LED codes and BOOT-button recovery

Status LED (`lumitron_led`), in addition to the existing states:

| state | look | source |
|---|---|---|
| `updating` | blue, solid (replaces the base colour; a new `led` value in the state reply) | checking or installing; LEDs blank |
| `rolled_back` | magenta pulse x2 | `slot.json` event `rolled_back`, until the next install or `update dismiss` |
| `abi` | violet pulse x3 | an available update needs a different MicroPython (USB reflash) |
| ABI mismatch, nothing runnable | violet solid, app not running | frozen `main.py` (section 5.3) |
| crash loop, nothing to roll back to | red solid, app not running | frozen `main.py` (section 5.3) |
| boot window | dim blue for 1.5 s at start, then off | frozen `boot.py`: press BOOT now for recovery |
| recovery | white flash x2 | BOOT was pressed in the window |

The frozen layer drives the LED itself (it can't import the app): pin and byte order from `device.json`
`status_led` (default pin 21, `rgb`; `null` = no LED), at a fixed low level.

**BOOT-button recovery.** GPIO0 is a strapping pin: held while power is applied, the ESP32-S3 enters the ROM
download mode and MicroPython never starts. So recovery uses a window *after* start: plug in (or reset), wait for
the status LED to turn blue, press BOOT until it flashes white (1.5 s window, 100 ms debounce). Recovery then:

- switches to the previous slot if it is complete (a manual rollback; the newer one is *not* marked bad, and
  `prev` becomes null);
- ends any trial and sets `hold` (no automatic installs until a manual "Check now");
- if there is no previous slot, only ends the trial and sets `hold`.

Wi-Fi setup from recovery mode belongs to provisioning (wave D, "Set up panel"). USB recovery always works: Ctrl-C
(any `mpremote` command) lands at the REPL without a reset, and raw-REPL soft resets don't start the app.

## 9. Measurements (board: ESP32-S3-Zero, MicroPython v1.29.0 `ESP32_GENERIC_S3`, 2026-12-10)

| what | result |
|---|---|
| `hashlib` | `sha256` yes, **no `sha512`**: Ed25519 needs a pure-Python SHA-512 (`ota_ed25519.py`) |
| Ed25519 verify, 3000-byte message (`.mpy`, 240 MHz) | **1.52-1.62 s** (two runs + one bad signature) |
| of which SHA-512 of 3000 bytes | 0.87 s (~37 ms per 128-byte block) |
| SHA-512 of 32 bytes | 37 ms |
| expected for a real manifest (~2.5-3.5 KB, 26 files) | ~1.5-1.8 s at 240 MHz (the coordinator's clock); ~2.5 s at 160 MHz |
| Verdict | practical: verify runs once per check, with the LEDs blank. No alternative needed |
| TLS GET (`requests`, github.io + raw.githubusercontent.com) | connect + headers 0.37-0.51 s; 9-14 KB bodies in 0.43-0.70 s total |
| internal RAM during a TLS session | drops ~24 KB (218 KB free, 131 KB largest block -> 194 KB / 115 KB) |
| same, with the coordinator built and a scene module loaded, LEDs blank | 212 KB -> **188 KB free, 110 KB largest block** during the session |
| GC heap (PSRAM) | 2.06 MB free bare, 1.93 MB with the coordinator; TLS barely touches it |
| `machine.WDT` re-create with `timeout=0x7fffffff` after `timeout=5000` | re-configures; the board survived 8 s unfed, so "disarm" works |
| `os.rename` onto an existing file | replaces it (LittleFS), used for every atomic write |
| LittleFS | 512 blocks x 4096 B = 2 MiB (`vfs` partition 0x200000); 166 blocks free before migration |
| GPIO0 (BOOT) | reads 1 released (internal pull-up) |

Verdict on TLS: ample headroom with the LEDs blank (the updater also unloads the scene first). mbedTLS peak during
the handshake is higher than the in-session figure; 110 KB contiguous internal RAM covers it comfortably.

## 10. Security notes

- **TLS doesn't authenticate the server.** MicroPython's `requests` on this build doesn't verify certificates
  (no CA bundle). TLS gives privacy and makes tampering harder; **authenticity comes from the Ed25519 signature
  plus per-file sha256**, which hold even over plain http (the dev feed).
- **Replay/downgrade:** an old signed manifest can't downgrade a panel (strictly newer versions only), can't cross
  channels (`channel` is signed) and can't install a bad version automatically. A feed that withholds updates
  (freeze attack) is not detected; acceptable for this project.
- **Frozen key:** an update can't change the trusted key. A compromised release key needs USB re-provisioning.
- **Untrusted text:** manifest strings reach the PC only through the state reply (`available` version string,
  which passed the version regex); `notes` is not sent.
- **Size caps before verification:** the feed read stops at 16 KB, each file at its manifest `size`, so a hostile
  server can't fill RAM or flash before the signature/hash checks fail.

## 11. Protocol additions (proto 1, additive)

State object (PROTOCOL.md section 4.1) gains:

| key | type | meaning |
|---|---|---|
| `version` | str | running version (`"0.4.1"`), `"dev"` when not running from a slot (desktop, legacy install) |
| `channel` | str | `stable` / `beta` |
| `update` | object | see below |

```json
"update": {"state": "idle", "available": null, "reason": null, "last_check": 1765400000, "progress": null,
           "auto": "auto", "slot": "a", "trial": false, "event": null, "hold": false, "key": "release"}
```

| `state` | meaning | `reason` |
|---|---|---|
| `idle` | nothing to do (up to date, or never checked) | null |
| `checking` | fetching / verifying the feed | null |
| `available` | a newer verified version wasn't installed: `notify`, a `check`, or a gate failed | null, or the gate: `no time`, `rail usb`, `user present`, `outside window`, `bad version` |
| `downloading` | installing into the spare slot (`progress` set) | null |
| `installing` | files done, writing the manifest and flipping the pointer (a reset follows) | null |
| `failed` | the last check/install failed; the panel keeps running the current version | `no wifi`, `net: ...`, `http 404`, `bad feed`, `bad signature`, `schema`, `channel`, `abi`, `boot layer too old`, `hash <file>`, `short read <file>`, `no space`, `rail usb`, ... |
| `disabled` | updates can't run on this panel | `no slot` (legacy install / desktop), `no key`, `insecure feed` |

- `reason`: at most 60 chars. `available`: the newer version string, else null.
- `last_check`: Unix seconds (converted from the port's 2000 epoch if needed) of the last verified feed, or null.
- `progress`: `[done, total]` files while downloading, else null.
- `auto`: the `auto_update` setting. `slot`: active slot or null. `trial`: on trial. `event`/`hold`: from
  `slot.json`. `key`: the `ota_key.json` name, or null.

New UDP 5007 and TCP 5008 command (identical validation, idempotence and reply shape):

| transport / cmd | args | reply extras | effect |
|---|---|---|---|
| UDP `update` / TCP `update` | `action`: `check` / `install` / `dismiss` / `settings`; for `settings`: `auto?`, `channel?`; for `install`: `usb_ok?` (bool) | `update` | `check`: fetch + verify + report (runs in the background; poll `state`). `install`: the same, then install if newer and the gates pass (manual "Update now"; clears `hold`; `usb_ok: true` skips the rail gate, section 6.2; older firmware ignores it and still answers `rail usb`). `dismiss`: clear `event` (stops the `rolled_back` LED) and a `failed` state. `settings`: save `auto_update` / `channel` into `device.json` (the manager's per-panel setting). While a check runs, `check`/`install` just return the status (idempotent for a resent `id` or repeated click). On trial: `"on trial"`; disabled: `"updates disabled: <reason>"`. TCP `update` was added under proto 1: older firmware answers `"unknown cmd"` (the host falls back to UDP `update`). |

Optional away report on UDP `state` (and `hello`):

| cmd | arg | effect |
|---|---|---|
| `state` | `away?` (bool) | `true` when the host screen is locked or user is idle >= N minutes (default 10), `false` when active. Stale on the panel after 5 min without a report. Additive under proto 1: older firmware ignores unknown keys on `state`. |

## 12. Dev workflow (`firmware/tools/ota_dev.py`)

```
python3 tools/ota_dev.py keygen                         # throwaway dev key in ~/.config/lumitron/ (never committed)
python3 tools/ota_dev.py build --version 0.4.1          # .mpy bundle + signed feed in build/ota_feed/
python3 tools/ota_dev.py serve --port 8765              # local http feed for dev_feed panels
python3 tools/ota_dev.py backup  --port /dev/ttyACM0    # whole board filesystem -> a dated folder
python3 tools/ota_dev.py migrate --port /dev/ttyACM0 --feed http://<pc-ip>:8765
python3 tools/ota_dev.py usb-install --port ...         # put the current build into the active slot over USB
```

Fault injection for tests: `build --crash` (entry module raises at start), `--hang` (spins without feeding the
watchdog), `--bad-sig`, `--bad-hash`, `--mpy N`.

`migrate` order (each step leaves a bootable board): fill `/slot_a` (manifest last) and write `slot.json`, then
`ota_key.json`, the `device.json` OTA keys (existing keys kept), then `slotboot.py`, `boot.py`, and `main.py` last.
The old root app files stay (shadowed: the slot is first on `sys.path`) until `clean-root` deletes them after the
new layout has booted; until then a module dropped from a later release could still import from the root.
`tools/build_mpy.py --upload` writes the root, so on a slot-layout board use `usb-install` instead.

## 13. Deviations from the roadmap and open questions

- Roadmap section 5 (`/staging`, `/prev`, `/TRIAL`, file moves in `boot.py`) is replaced by the slots (section 0).
- "Frozen boot.py" is three files (section 5.1), for the raw-REPL reason, ~390 lines (~260 non-blank, non-comment) rather than ~50.
- The status LED `updating` is solid, not a distinct "colour while downloading" pattern per step.
- `auto_update` and `channel` live in `device.json` as section 0 says; provisioning sets both, and the Manager sets
  `channel` with `update settings` (roadmap section 5 item 7). Gift panels are provisioned with `auto`.
- Committed-slot crash loops re-enter probation (section 5.3), so a slot that breaks later (e.g. a corrupt `.mpy`)
  also rolls back. Not in the roadmap.
- `bad_versions` is `slot.json` `bad`; manual install may retry a bad version.
- MicroPython's `requests` follows 30x redirects, so "no redirects" (sections 4.1, 6.3) is not enforced on the panel;
  acceptable because the Ed25519 manifest signature and per-file sha256 are checked regardless of where bytes come
  from. Downloads also use blocking `requests.get()` per file (TLS handshake ~0.4-0.5 s, up to 15 s per stalled read,
  120 s per-file deadline) during maintenance, so UDP replies can stall briefly.
- The 1.5 s BOOT-button recovery window runs on every soft reset (including `mpremote`) by design:
  `machine.reset_cause()` cannot tell raw-REPL soft reboots apart from ordinary soft resets.
- Auto-install now triggers on `away: true` + `rail == "main"` (section 6.1), with the 03:00-05:00 local window kept
  as a fallback when no host reports away-ness.
- Open: section 5 of the roadmap says "every 6 h"; this design checks once a day in the window and once a day while
  the host reports away (a check blanks the LEDs for a few seconds), plus on demand.
