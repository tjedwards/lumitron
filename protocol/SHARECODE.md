# Lumitron share codes (format 1)

A share code carries a small picture or animation inside a text string that friends send each other through any
messenger. The recipient's PC app decodes it and pushes the pixels to their panel over the LAN protocol
(`PROTOCOL.md` section 5, `show_picture`). The Pages preview (`web/p/`) decodes it in the browser.

**Once codes are shared, format 1 is frozen.** Any change that makes a format-1 decoder accept a code it rejected
before, or read a code differently, needs a new version byte. Test vectors: [`fixtures/sharecode/`](fixtures/sharecode/);
every decoder (host Python `host/src/lumitron_host/sharecode.py`, Pages JS `web/p/sharecode.js`) must match them.

## 1. Text forms

A decoder turns the input text into `<data>` with exactly these steps, in order:

1. **Raw cap:** input longer than **32768 characters** is rejected before anything else.
2. **Whitespace:** delete every U+0020 (space), U+0009 (tab), U+000A (LF) and U+000D (CR), anywhere (messengers wrap
   long lines). Only these four: not `\s`, not U+00A0, U+FEFF, U+000B or U+000C (those make the input invalid).
3. **Form:** match the result against these, in order (scheme and host compared ASCII case-insensitively; everything
   else case-sensitive; nothing is percent-decoded and no dot-segments are resolved):

   | form | rule | example |
   |---|---|---|
   | preview link | `^https?://` + host (`[^/?#]+`) + path + optional `?query` (`[^#]*`, ignored) + `#` + `<data>`, where path is exactly one of: ends in `/p`, `/p/` or `/p/index.html` | `https://tjedwards.github.io/lumitron/p#<data>` |
   | app link | `^lumitron://p/` + `<data>`, with at most one trailing `/` removed | `lumitron://p/<data>` |
   | bare code | anything else is taken as `<data>` as a whole | `<data>` |

   "path ends in `/p`" means the path string (from the first `/` after the host, up to `?` or `#`) equals `/p` or ends
   with `/p`; same for the other two suffixes. Any host is accepted so forks can host their own preview; any other
   scheme (e.g. `javascript:`) falls through to "bare code" and then fails the alphabet check.
4. **Alphabet and length:** `<data>` must be 1..**22000** characters of **base64url without padding**
   (RFC 4648 section 5: `A-Z a-z 0-9 - _`). Any other character, including `=`, `+`, `/`, `#`, `:` and `?`, is
   rejected.
5. **Canonical base64:** a length with remainder 1 mod 4 is rejected. When the length is 2 mod 4 the last character's
   low 4 bits must be 0; when 3 mod 4 its low 2 bits must be 0 (no non-zero unused trailing bits). Note that Python's
   `base64.urlsafe_b64decode` and browsers' `atob` do **not** check these: implementations check them themselves.

Encoders emit the preview link form `https://tjedwards.github.io/lumitron/p#<data>` or the bare code.

## 2. Binary layout

`base64url-decode(<data>)` gives:

| offset | size | field |
|---|---|---|
| 0 | 1 | `version` = `0x01`. Kept outside the compressed part so a decoder can reject unknown versions without inflating. Any other value is rejected. |
| 1 | rest | a **zlib stream** (RFC 1950) whose inflated content is the *body* (section 3) |

zlib rules (with `cmf` = byte 1, `flg` = byte 2):
- At least 6 bytes of zlib stream (`len(data) >= 7`).
- `(cmf & 0x0F) == 8` (deflate), `(cmf >> 4) <= 7` (window ≤ 32 KB), `((cmf << 8) | flg) % 31 == 0`,
  `(flg & 0x20) == 0` (no preset dictionary). `FLEVEL` (top 2 bits of `flg`) is ignored.
  Decoders do not check back-reference distances against the declared window (stock zlib doesn't either; bodies are
  ≤ 16 KB anyway). Encoders should write `CINFO = 7` (zlib's default) so strict decoders agree.
- The deflate data must be valid (RFC 1951) and reach its final block.
- The 4-byte big-endian Adler-32 trailer must match the inflated body.
- The stream must end exactly at the end of the data: any byte after the Adler-32 is rejected.
- Inflate at most **16384** bytes of output: if the body would be larger, reject at once (don't keep inflating).
  Implementations must stream/bound the inflate (a 16.5 KB input can otherwise inflate to ~17 MB).

## 3. Body

All multi-byte integers little-endian. A body shorter than 7 bytes is rejected.

| offset | size | field | rule |
|---|---|---|---|
| 0 | 1 | `w` | 1..64 |
| 1 | 1 | `h` | 1..64 |
| 2 | 1 | `frames` | 1..32 |
| 3 | 1 | `loops` | animation (`frames` ≥ 2): 0 = recipient's default, 1..255 = play that many times. Still (`frames` = 1): must be 0 |
| 4 | 2 | `delay_ms` | animation: 20..10000, time each frame is shown. Still: must be 0 |
| 6 | 1 | `pal` | `0x01..0x10`: that many explicit palette entries follow. `0x80 \| id`: built-in palette `id` (section 4), no entries follow. Any other value (incl. `0x00`, `0x11..0x7F`, unknown ids) is rejected |
| 7 | 3·E | palette | E explicit entries of `r, g, b` (sRGB, 8 bits each) |
| 7+3E | frames·F | pixels | `F = (w·h + 1) div 2` bytes per frame |

Where `E` = `pal` for an explicit palette, else 0; palette size `P` = `pal` for an explicit palette, else 16.

Pixels: each frame is `w·h` palette indices, 4 bits each, row-major, **top row first, left to right**; the first pixel
of each byte is in the **high nibble**. Each frame starts on a byte boundary; if `w·h` is odd the low nibble of each
frame's last byte is padding and must be 0. Every index must be `< P`.

The body length must be exactly `7 + 3E + frames·F`, and at most 16384. Anything shorter, longer or violating a rule
above is rejected: a decoder never guesses or truncates. (So 64×64 allows at most 7 frames; 21×32 allows all 32.)

Palette entries may repeat, need not be sorted and need not all be used. Colour 0 has no special meaning (no
transparency in format 1).

## 4. Built-in palettes

Built-in palettes are frozen with the format. An unknown id is rejected.

- **id 0, `vga16`** (the classic 16-colour text-mode palette), index 0..15:
  `000000 0000aa 00aa00 00aaaa aa0000 aa00aa aa5500 aaaaaa 555555 5555ff 55ff55 55ffff ff5555 ff55ff ffff55 ffffff`
- **id 1, `gray16`**: index i = `(17·i, 17·i, 17·i)`, i.e. `000000 111111 ... ffffff`.

Encoders may use a built-in palette when the picture's colours are a subset of it (saving up to 48 bytes); decoders
treat it exactly like the same colours sent explicitly.

## 5. Playback (recipient)

- Still: shown for the recipient's notification time, then a badge until dismissed.
- Animation: frames play in order, each for `delay_ms`; the whole sequence plays `loops` times (0 = recipient's
  default, 3 on the panel), then a badge until dismissed.
- The recipient may clamp the total play time (the panel does: at most 60 s); that is playback policy, not decoding.

## 6. Fitting to the recipient's panel

The recipient's panel size is `cols × rows` (from `BPONG`: 11×16, 21×31, 21×32, or their landscape equivalents 16×11,
31×21, 32×21). The PC app fits the decoded picture before sending; the panel accepts only its exact size. The first
matching rule wins:

1. `w = cols` and `h = rows`: as is.
2. picture 21×32 on a 21×31 panel: drop the bottom row (`src` row 31); symmetrically, 32×21 on 31×21 drops the rightmost
   column (`src` col 31).
3. picture 21×31 on a 21×32 panel: add a bottom row filled with the **darkest palette entry** (lowest `r+g+b`, ties
   to the lowest index; for a built-in palette, of its 16 entries); symmetrically, 31×21 on 32×21 adds a rightmost column
   filled with the darkest palette entry.
4. `ceil(w/2) = cols` and `ceil(h/2) = rows`: exact /2 nearest-neighbour, `dst(x, y) = src(2x, 2y)` (x, y from the
   top-left). E.g. 21×32, 21×31 or 22×32 → 11×16 (and 32×21 / 31×21 → 16×11).
5. otherwise: reject ("picture is W×H, this panel is C×R").

Rules 2 and 3 apply only to that pair of sizes (not e.g. 11×17 on 11×16): the 21×31 and 21×32 profiles differ by one
row and friends own both, so rejecting would make sharing between them impossible. Index 0 is not used for the new row
because it may be any colour and the palette may have no free slot for black.

Fitting applies to every frame, keeps `frames`, `loops`, `delay_ms` and the palette (a built-in one is expanded to
its 16 entries), and re-packs each frame with a zero padding nibble when the new `cols·rows` is odd. Upscaling and
any other resampling are never done: the sender picks the size.

## 7. Decoder errors

Decoders report one short reason (e.g. `bad base64`, `unknown version 2`, `bad zlib`, `checksum mismatch`,
`body too large`, `bad size 0x5`, `bad palette`, `index out of range`, `bad length`). The exact strings are not part of
the format; the test vectors fix only accept/reject and the decoded result.

## 8. Preview page and link handler rules

- `web/p/` loads no external scripts or styles and sets a Content-Security-Policy that forbids them.
- It never inserts the fragment, decoded values or error text as HTML (text nodes / `textContent` only).
- The "Send to Lumitron" link `lumitron://p/<data>` is built only from a `<data>` that decoded successfully; a
  "Copy code" button is always offered too (long codes may exceed some OS custom-scheme limits).
- The PC's `lumitron://` handler passes the URI as one argument (`.desktop` `Exec=... share open %u`, never through a
  shell) and treats it as text, never as an option.

## 9. Test vectors

`fixtures/sharecode/vectors.json` (hex is lowercase):

```
{"format": 1,
 "valid":   [{"name", "text", "w", "h", "frames", "loops", "delay_ms",
              "palette": ["rrggbb", ...], "frames_hex": ["<4bpp frame bytes>", ...]}],
 "invalid": [{"name", "text", "why"}],
 "fit":     [{"name", "text", "panel": [cols, rows],
              "result": null | {"w", "h", "palette": [...], "frames_hex": [...]}}]}
```

`text` is the whole input (code, link, or wrapped text). `palette` is always the resolved palette (built-ins
expanded). The host test and the JS test run `valid` and `invalid`; the host also runs `fit` (the preview page does
not fit). `generate.py` in the same folder rebuilds the file from its case list.
