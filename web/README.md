# web/

Static pages for GitHub Pages (`https://tjedwards.github.io/lumitron/`). No build step, no external scripts.

- `index.html`, `style.css` — the getting-started guide for gift recipients, served at the site root (the QR code
  in `docs/guide-qr.svg` / `.png` points there). `tools/release.py assemble` copies them, plus the logo from
  `host/.../brand/lumitron.svg`, on every release run; the site only changes when a release (or a manual Release
  run) deploys it.

- `p/` — the share-code preview (`/lumitron/p#<data>`, format in `protocol/SHARECODE.md`). It decodes the code in
  the browser (`sharecode.js`, with its own small inflate), draws it, and offers "Send to Lumitron"
  (`lumitron://p/<data>`, handled by the PC app) and "Copy code".

## Checking the decoder

`sharecode.js` must decode every vector in `protocol/fixtures/sharecode/vectors.json` exactly like the host's
`lumitron_host/sharecode.py`.

- With node: `node web/p/sharecode.test.js` (CI runs this).
- Without node: from the repository root run `python3 -m http.server -d . 8000`, open
  `http://localhost:8000/web/p/test.html` and check that it reports `PASS: … 0 failed`.
  `test.html?vectors=<file>.json` runs another file of the same shape placed in `web/p/` (e.g. a throwaway
  corpus of random codes and bit-flipped mutants decoded by the Python side); don't commit such files.
