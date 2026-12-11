#!/usr/bin/env python3
"""
tools/ota_manifest.py -- Build, sign and check OTA manifests (`firmware.json`, protocol/OTA.md section 4).

The reference implementation of the feed format, shared by the dev tool (tools/ota_dev.py), the
desktop tests and the release pipeline. Pure Python (no `cryptography` needed): Ed25519 signing
uses the same curve code as the panel's verifier (firmware/ota_ed25519.py), checked against the
RFC 8032 test vectors in tools/test_ota_sim.py.

    m = build_manifest(files_dir, version="0.4.0", channel="beta", ...)
    feed_bytes = signed_feed(m, seed32)       # the exact bytes of <channel>/firmware.json
    manifest = parse_feed(feed_bytes, pub32)  # raises ValueError unless signed and well-formed

Keys: a 32-byte Ed25519 seed (private) and the 32-byte public key. NEVER commit a seed. The dev tool
keeps its throwaway seed outside the repo (~/.config/lumitron/ota_dev_key).
"""

import hashlib
import json
import os
import re
import sys

FIRMWARE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if FIRMWARE not in sys.path:
    sys.path.insert(0, FIRMWARE)

import ota_ed25519 as ed  # noqa: E402

SCHEMA = 1
PRODUCT = "lumitron-panel"
FEED_PREFIX = b'{"manifest":'
FEED_MID = b',"sig":"'
FEED_SUFFIX = b'"}'
PATH_RE = re.compile(r"^[a-z0-9_]{1,40}\.(mpy|py|json)$")
VERSION_RE = re.compile(r"^(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})(-beta\.([1-9][0-9]{0,3}))?$")
FILES_BASE_RE = re.compile(r"^([a-z0-9._-]+/)*$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
SIG_RE = re.compile(rb"^[0-9a-f]{128}$")
CHANNELS = ("stable", "beta")
MAX_FEED_BYTES = 16384
MAX_FILES = 64
MAX_NOTES = 200

# Names the frozen layer owns: never inside a slot (they would shadow or confuse it).
RESERVED = ("boot.py", "boot.mpy", "main.py", "main.mpy", "slotboot.py", "slotboot.mpy", "manifest.json",
            "slot.json", "ota_key.json", "device.json", "local_secrets.py", "local_secrets.mpy", "lumitron.json")


# --- Ed25519 signing (PC side only) ------------------------------------------------------------
def _scalarmult(k, p):
    q = (0, 1, 1, 0)
    while k:
        if k & 1:
            q = ed._add(q, p)
        p = ed._double(p)
        k >>= 1
    return q


def _expand(seed):
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def public_key(seed):
    a, _ = _expand(seed)
    return ed._encode(_scalarmult(a, ed._B))


def sign(seed, message):
    a, prefix = _expand(seed)
    pub = ed._encode(_scalarmult(a, ed._B))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % ed._L
    r_enc = ed._encode(_scalarmult(r, ed._B))
    k = int.from_bytes(hashlib.sha512(r_enc + pub + message).digest(), "little") % ed._L
    s = (r + k * a) % ed._L
    return r_enc + s.to_bytes(32, "little")


# --- manifest ---------------------------------------------------------------------------------
def canonical(obj):
    """The signed bytes: sorted keys, no whitespace, ASCII only."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def version_key(v):
    """Sort key for a version string: 1.2.3-beta.4 < 1.2.3. None if malformed."""
    m = VERSION_RE.fullmatch(v) if isinstance(v, str) else None
    if not m:
        return None
    beta = int(m.group(5)) if m.group(5) else 10000
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), beta)


def file_entry(path, data):
    return {"path": path, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


def build_manifest(files, version, channel, proto, mpy, micropython, entry="lumitron_coord",
                   min_boot=1, created=None, notes=""):
    """files: {slot path: bytes}. micropython: {"version", "build", "sha256"} of the pinned firmware image."""
    if version_key(version) is None:
        raise ValueError("bad version %r" % version)
    entries = []
    for path in sorted(files):
        if not PATH_RE.fullmatch(path) or path in RESERVED:
            raise ValueError("bad slot path %r" % path)
        entries.append(file_entry(path, files[path]))
    if not any(e["path"] == entry + ".mpy" or e["path"] == entry + ".py" for e in entries):
        raise ValueError("entry module %s is not in the bundle" % entry)
    m = {
        "schema": SCHEMA,
        "product": PRODUCT,
        "version": version,
        "channel": channel,
        "proto": proto,
        "mpy": mpy,
        "micropython": dict(micropython),
        "min_boot": min_boot,
        "entry": entry,
        "files_base": "fw/%s/" % version,
        "files": entries,
    }
    if created:
        m["created"] = created
    if notes:
        m["notes"] = notes[:MAX_NOTES]
    errs = check_manifest(m)
    if errs:
        raise ValueError("; ".join(errs))
    return m


def check_manifest(m):
    """Structural checks the panel also makes (firmware/updater.py check_manifest). [] = ok."""
    errs = []
    if not isinstance(m, dict):
        return ["manifest is not an object"]
    if m.get("schema") != SCHEMA:
        errs.append("schema")
    if m.get("product") != PRODUCT:
        errs.append("product")
    if version_key(m.get("version")) is None:
        errs.append("version")
    for k in ("proto", "mpy", "min_boot"):
        if not isinstance(m.get(k), int) or isinstance(m.get(k), bool):
            errs.append(k)
    mp = m.get("micropython")
    if not isinstance(mp, dict) or not all(isinstance(mp.get(k), str) for k in ("version", "build", "sha256")):
        errs.append("micropython")
    elif not (HEX64_RE.fullmatch(mp["sha256"]) or mp["sha256"] == "unpinned"):
        errs.append("micropython.sha256")
    if m.get("channel") not in CHANNELS:
        errs.append("channel")
    entry = m.get("entry")
    if not isinstance(entry, str) or not re.fullmatch(r"[a-z0-9_]{1,40}", entry):
        errs.append("entry")
    base = m.get("files_base")
    if (not isinstance(base, str) or len(base) > 80 or not FILES_BASE_RE.fullmatch(base)
            or any(seg in (".", "..") for seg in base.split("/")[:-1])):
        errs.append("files_base")
    if not isinstance(m.get("notes", ""), str) or len(m.get("notes", "")) > MAX_NOTES:
        errs.append("notes")
    files = m.get("files")
    if not isinstance(files, list) or not 0 < len(files) <= MAX_FILES:
        errs.append("files")
        return errs
    seen = set()
    for f in files:
        p = f.get("path") if isinstance(f, dict) else None
        if not isinstance(p, str) or not PATH_RE.fullmatch(p) or p in RESERVED or p in seen:
            errs.append("file path %r" % (p,))
            continue
        seen.add(p)
        size = f.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or not 0 <= size <= 262144:
            errs.append("size of %s" % p)
        h = f.get("sha256")
        if not isinstance(h, str) or not HEX64_RE.fullmatch(h):
            errs.append("sha256 of %s" % p)
    if isinstance(entry, str) and entry + ".mpy" not in seen and entry + ".py" not in seen:
        errs.append("entry not in files")
    return errs


def signed_feed(manifest, seed):
    """The exact bytes of firmware.json: {"manifest":<canonical manifest>,"sig":"<hex>"}."""
    body = canonical(manifest)
    sig = sign(seed, body)
    return FEED_PREFIX + body + FEED_MID + sig.hex().encode("ascii") + FEED_SUFFIX + b"\n"


def split_feed(raw):
    """(manifest bytes, signature bytes) from firmware.json bytes, or raise ValueError."""
    raw = raw.rstrip(b"\r\n")
    if len(raw) > MAX_FEED_BYTES or not raw.startswith(FEED_PREFIX) or not raw.endswith(FEED_SUFFIX):
        raise ValueError("not a firmware.json feed")
    i = raw.rfind(FEED_MID)
    if i < 0:
        raise ValueError("no signature")
    body = raw[len(FEED_PREFIX):i]
    sig_hex = raw[i + len(FEED_MID):-len(FEED_SUFFIX)]
    if not SIG_RE.fullmatch(sig_hex):
        raise ValueError("signature must be 128 lowercase hex chars")
    return body, bytes.fromhex(sig_hex.decode("ascii"))


def parse_feed(raw, pub):
    body, sig = split_feed(raw)
    if not ed.verify(pub, body, sig):
        raise ValueError("bad signature")
    m = json.loads(body)
    errs = check_manifest(m)
    if errs:
        raise ValueError("bad manifest: " + ", ".join(errs))
    return m


if __name__ == "__main__":
    print(__doc__)
