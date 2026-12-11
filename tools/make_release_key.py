#!/usr/bin/env python3
"""
tools/make_release_key.py -- Make the Lumitron release signing key (Ed25519). Run ONCE, by the owner, on a trusted
machine. See docs/RELEASING.md ("One-time setup").

It prints:
  1. the private seed (64 hex) -- goes into the GitHub `release` environment secret OTA_SIGNING_KEY and an offline
     backup (password manager). It is never written to a file by this tool;
  2. the public key, and the two source lines to commit (firmware/tools/bundle.py and
     host/src/lumitron_host/host_update.py, RELEASE_PUBLIC_KEY);
  3. the panel's /ota_key.json for the frozen boot layer (installed over USB at provisioning).

  python3 tools/make_release_key.py              # refuses unless stdout is a terminal
  python3 tools/make_release_key.py --public-only < seed.txt   # re-derive the public key from a seed on stdin

Losing the seed means no more panel updates until every panel is re-provisioned over USB with a new key.
Leaking it means anyone can sign updates: rotate (docs/RELEASING.md "Key compromise").
"""

import argparse
import json
import os
import re
import secrets
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "firmware", "tools"))

import ota_manifest as om  # noqa: E402


def public_lines(pub_hex):
    return "\n".join([
        "Public key: %s" % pub_hex,
        "",
        "Commit these (same value in both files):",
        "  firmware/tools/bundle.py:                 RELEASE_PUBLIC_KEY = \"%s\"" % pub_hex,
        "  host/src/lumitron_host/host_update.py:    RELEASE_PUBLIC_KEY = \"%s\"" % pub_hex,
        "",
        "Panel frozen layer, /ota_key.json (installed over USB at provisioning):",
        "  " + json.dumps({"ed25519": pub_hex, "name": "release"}),
    ])


def main(argv=None):
    ap = argparse.ArgumentParser(description="Make the Lumitron release signing key (Ed25519).")
    ap.add_argument("--public-only", action="store_true", help="read a seed (64 hex) on stdin, print its public key")
    ap.add_argument("--force", action="store_true", help="print the seed even if stdout is not a terminal")
    args = ap.parse_args(argv)

    if args.public_only:
        raw = sys.stdin.readline().strip()
        if not re.fullmatch(r"[0-9a-f]{64}", raw):
            print("expected 64 lowercase hex characters on stdin", file=sys.stderr)
            return 1
        print(public_lines(om.public_key(bytes.fromhex(raw)).hex()))
        return 0

    if not sys.stdout.isatty() and not args.force:
        print("refusing to print a new private key into a pipe or file (it could end up in a log); run it in a "
              "terminal, or pass --force if you know where the output goes", file=sys.stderr)
        return 1

    seed = secrets.token_bytes(32)
    pub = om.public_key(seed).hex()
    print("=" * 78)
    print("PRIVATE SEED (shown once, never saved by this tool):")
    print()
    print("  " + seed.hex())
    print()
    print("1. GitHub: Settings -> Environments -> `release` -> Add environment secret")
    print("   name OTA_SIGNING_KEY, value = the seed above. Or, without the clipboard:")
    print("     gh secret set OTA_SIGNING_KEY --env release --repo tjedwards/lumitron   (then paste, Enter, Ctrl-D)")
    print("2. Store an offline backup (password manager entry \"Lumitron release key\").")
    print("3. Clear this terminal's scrollback and your clipboard history afterwards.")
    print("=" * 78)
    print()
    print(public_lines(pub))
    return 0


if __name__ == "__main__":
    sys.exit(main())
