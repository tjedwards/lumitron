# Releasing Lumitron

One tag releases everything: the panel firmware bundle (over-the-air, `protocol/OTA.md`), the Windows PC app
(installer + self-update) and the update feed on GitHub Pages. `.github/workflows/release.yml` does the work;
`tools/release.py` is the code it runs, and `tools/release.py dry-run` runs the same code locally.

## One-time setup (owner)

Do these once, before the first tag. The workflow can't check most of them, so don't skip any.

1. **Make the signing key** on a trusted machine, in a terminal (never in a pipe or a log):
   ```bash
   python3 tools/make_release_key.py
   ```
   It prints the private seed once, then the public key.
   - Put the seed in the `release` environment secret (step 3). `gh secret set OTA_SIGNING_KEY --env release`
     reads it from stdin, so it doesn't pass through the clipboard.
   - Keep an offline backup in a password manager. Lost seed = no panel updates until every panel is
     re-provisioned over USB.
   - Clear the terminal scrollback and clipboard history afterwards.
   - Commit the public key in **both** `firmware/tools/bundle.py` and
     `host/src/lumitron_host/host_update.py` (`RELEASE_PUBLIC_KEY`, same value; a host test checks).
   - The printed `ota_key.json` goes on each panel at provisioning (frozen boot layer, over USB).
2. **Pin the MicroPython image**: set `MICROPYTHON["sha256"]` in `firmware/tools/bundle.py` to the sha256 of the
   exact `ESP32_GENERIC_S3` v1.29.0 `.bin` the panels are flashed with. `release.py sign` refuses `"unpinned"`.
3. **Environment `release`** (Settings -> Environments -> New environment):
   - *Required reviewers*: yourself. **Required**, not optional: the workflow file comes from the tagged commit,
     so this approval (with 2FA) is the gate that keeps a stolen token or a bad tag from reaching the key.
     *Status: enabled 2026-12-22.*
   - *Deployment branches and tags*: "Selected", add the tag rules `v*.*.*`.
   - Environment secret `OTA_SIGNING_KEY` = the seed (64 lowercase hex).
   - Don't create a repository-level secret with that name.
4. **Tag ruleset** (Settings -> Rules -> Rulesets -> New tag ruleset): target `v*`, restrict creation, update
   and deletion to yourself (bypass list = admin only). Leave non-fast-forward blocked.
5. **Pages**: Settings -> Pages -> Source = **GitHub Actions**. Then Settings -> Environments -> `github-pages`
   -> *Deployment branches and tags*: keep `main` and **add the tag rule `v*.*.*`**. The default allows only
   `main`, which would block the deploy of every tag run.
6. **Actions**: Settings -> Actions -> General -> Workflow permissions = *Read repository contents* (each job
   asks for what it needs). Consider "Require approval for all outside collaborators".

## Cutting a release

Version numbers: `X.Y.Z` (stable) or `X.Y.Z-beta.N` (beta). The tag is `v` + that. `host/pyproject.toml` must say
the same version (PEP 440 spelling `X.Y.ZbN` is fine for betas); the workflow refuses a mismatch.

1. On `main`, with CI green:
   ```bash
   # edit host/pyproject.toml: version = "0.5.0b1"
   (cd host && uv lock)
   git commit -am "Release 0.5.0-beta.1"
   git tag -a v0.5.0-beta.1 -m "0.5.0-beta.1"
   git push origin main v0.5.0-beta.1
   ```
2. Approve the `release` environment when the run asks (Actions tab). The jobs, in order:
   - `check`: the tag is on `main` and matches pyproject; release-tool tests run.
   - `firmware`: pinned, hash-checked `mpy-cross` compiles the bundle; size and simulator checks run.
   - `windows`: PyInstaller onedir app and the Inno Setup per-user installer.
   - `sign`: signs `firmware.json` and `host.json` (with the tagged commit as `linux.commit`) for the tag's
     channels.
   - `publish`: GitHub Release with `Lumitron-Setup-<V>.exe`, `lumitron-feed-<V>.tar.gz` and `SHA256SUMS`.
   - `pages`: rebuilds the whole site from the releases' feed bundles (verifying every signature and hash) and
     deploys it.
3. Check `https://tjedwards.github.io/lumitron/beta/host.json` shows the new version. Your own panel and PC (on
   `beta`) pick it up within one poll interval.

Before tagging, check the pipeline locally:
```bash
python3 tools/release.py dry-run --version 0.5.0-beta.1      # real mpy-cross; --fake-mpy without it
```
It signs with a throwaway in-memory key, also publishes a synthetic previous version, and prints the Pages
tree it would deploy (`site/`) plus the per-release bundles (`releases/`).

### What gets published

```
https://tjedwards.github.io/lumitron/
  stable/firmware.json  stable/host.json  stable/fw/<current>/  stable/fw/<previous>/
  beta/firmware.json    beta/host.json    beta/fw/<current>/    beta/fw/<previous>/
  index.html style.css lumitron.svg   the getting-started guide (web/), target of docs/guide-qr.png
  p/                    share-code preview (web/p/ without its tests)
  thumbs/               scene thumbnails (host/src/lumitron_host/lumitron_assets/*.png) for the phone remote
```
- A **beta** tag publishes `beta/` only.
- A **stable** tag publishes `stable/` *and* `beta/`, so canaries on `X.Y.Z-beta.N` move to `X.Y.Z`.
- The previous release's `fw/` directory stays published, so a panel mid-download doesn't 404.

## Beta -> stable

After a day or two on your own desk on the beta:

The gift guide sends recipients to `releases/latest`, which GitHub resolves to the newest release that is **not** a
pre-release, i.e. the newest stable tag. Until a stable tag exists for the version you are gifting, recipients
download the older stable installer, and an app on the `stable` channel only updates when a newer stable is tagged.

1. Bump `host/pyproject.toml` to `X.Y.Z` (no beta suffix), `uv lock`, commit on `main` with no other changes.
2. `git tag -a vX.Y.Z -m X.Y.Z && git push origin main vX.Y.Z`, approve the run.

The stable build is rebuilt from that commit (the version is compiled in), so keep the bump commit free of
anything else.

## Pulling a bad release

1. Delete the GitHub Release (keep or delete the tag; a deleted release is ignored).
2. Actions -> Release -> *Run workflow* (on `main`). That run signs nothing; it rebuilds Pages from the
   remaining releases, so the channel goes back to the previous version.
3. Devices that already installed the bad version stay on it: neither panels nor PCs downgrade. Fix forward with
   a new, higher version. Windows PCs can't fetch the pulled installer any more (its URL is gone); a panel
   whose bad slot fails its health check rolls back by itself (`protocol/OTA.md` section 5.4).

The feed has no expiry, so a stale or replayed feed can hold devices on an old version (a "freeze"), and a
replayed signed manifest of a pulled panel release can still offer it to panels below it. With four panels this
is an accepted risk.

## Keys

### Planned rotation (old key still safe)

1. Make the new key (`make_release_key.py`) and add it as a new environment secret.
2. Panels: re-provision each one over USB with the new `ota_key.json`. Panels can't learn a new key over the air
   (the key is in the frozen layer), so plan this for when you can reach them.
3. PCs: release a version that pins the **new** public key while still being **signed by the old** one. PCs
   install it with the old trust, then trust only the new key. Swap `OTA_SIGNING_KEY` to the new seed after that
   release and before the next one.

### Key compromise (assume someone else can sign)

1. Delete `OTA_SIGNING_KEY` from the `release` environment at once, then make a new key.
2. Audit: GitHub sessions, PATs, SSH keys, deploy keys, recent tags, releases and workflow runs. Revoke anything
   you don't recognise.
3. Don't use the old key to ship the new one: an attacker could sign too. Tell each recipient directly (not via
   the app) to download and install the new release from the GitHub Releases page by hand.
4. Re-provision every panel over USB with the new key.
5. Commit the new public key in both files and release as usual.

## Provisioning a panel before gifting it

Before handing a panel to a recipient, flash the pinned MicroPython build and install the signed release firmware and
release public key over USB with `firmware/tools/provision.py`:

1. **Pin the MicroPython `.bin` sha256** in `firmware/tools/bundle.py` (`MICROPYTHON["sha256"]`) and commit it (see
   *One-time setup* step 2). If you haven't pinned it yet, `--flash --bin ... --allow-unpinned --dry-run` prints the
   image's sha256.
2. **Ensure `RELEASE_PUBLIC_KEY` is set** in `firmware/tools/bundle.py` (and matches `host_update.py`).
3. **Provision over USB** from `firmware/`. For the in-PC 21x32 gift panels use the wrapper, which adds the power
   settings they need (Molex sense on GP4, 650 mA USB budget), automatic updates and the wordmark scene:
   ```bash
   tools/provision_gift.sh panel-02 --channel stable --dry-run   # then again without --dry-run
   ```
   It defaults to `--channel beta` (for the burn-in); pass `--channel stable` for a panel that leaves the house.
   The general form, for other boards:
   ```bash
   python3 tools/provision.py --port /dev/ttyACM0 \
       --flash --bin /path/to/ESP32_GENERIC_S3-1.29.0.bin \
       --release-feed https://tjedwards.github.io/lumitron \
       --channel stable --auto auto \
       --profile 21x32 --sense-pin 4 --usb-ma 650 --name panel-02
   ```
   Without a power setting (`--sense-pin`, `--usb-ma`, `--main-ma`, `--rail-default`) the board fails safe on the USB
   rail and stays dim even with Molex power. `--auto notify` only reports updates (nothing in the Manager turns
   automatic installs on), so gift panels need `--auto auto`.
   Pass `--blank-board` if the ESP32-S3 is unformatted / in ROM download mode (otherwise `provision.py` refuses to
   erase flash unless a pre-flash REPL backup succeeds). Pass `--dry-run` first to inspect the plan without touching
   the board.
   - `provision.py` backs up any existing `device.json`, `local_secrets.py`, `slot.json`, and `ota_key.json` to
     `~/.config/lumitron/backup/` (`0700`/`0600`), verifies the `.bin` sha256, flashes MicroPython via `esptool`,
     downloads and verifies `<release-feed>/<channel>/firmware.json` and every `.mpy` with `RELEASE_PUBLIC_KEY`,
     installs the slot **committed** with `ota_key.json` (`"name": "release"`), writes the frozen boot layer
     (`main.py` last), and writes `device.json` with `dev_feed: false` and the default `feed_url`.
   - Re-running the same command without `--flash` is idempotent (every unchanged step is skipped).
4. **Never commit per-device data**: chip IDs, IPs, MACs, LAN tokens, Wi-Fi credentials, and the backups under
   `~/.config/lumitron/backup/` stay off the repo.

## What runs where

- Panel updates: `firmware/updater.py` reads `<channel>/firmware.json` (`protocol/OTA.md`).
- PC updates: `host/src/lumitron_host/host_update.py` reads `<channel>/host.json`:
  - Windows (installed app): downloads the installer from
    `github.com/tjedwards/lumitron/releases/download/` only, checks size and sha256, and runs it silently
    (per-user, no UAC) only after the user clicks *Update now* or *Install at next start*.
  - Linux, installed with `uv tool install`: after the user clicks *Update now*, runs `uv tool install --force`
    pinned to the release commit that the signed `host.json` names (`linux.commit`, set by `release.py sign
    --commit "$GITHUB_SHA"`), checks the new environment reports the version, then restarts the systemd unit.
    Log: `~/.cache/lumitron/host-update.log`. A release without `linux.commit` (0.5.0 and older) gets the
    tag-pinned command to run by hand.
  - Linux, running from a git checkout (`uv sync` + `lumitron install` in a clone): shows the `git pull`,
    `uv sync` and restart steps; it never touches the working tree.
  - Anything else: shows the pinned `uv tool install ... @vX.Y.Z` command.
- Windows packaging: `host/packaging/windows/` (`lumitron_app.py` entry, `lumitron.spec`, `lumitron.iss`).
