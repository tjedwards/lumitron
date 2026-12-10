/* Lumitron share codes, format 1: a dependency-free decoder for the Pages preview.
 *
 * Mirrors host/src/lumitron_host/sharecode.py and protocol/SHARECODE.md; both must agree on every
 * vector in protocol/fixtures/sharecode/vectors.json (web/p/test.html in a browser, or
 * `node web/p/sharecode.test.js`). It carries its own small RFC 1951 inflate instead of
 * DecompressionStream so the 16 KB output cap, the Adler-32 check and "no bytes after the stream"
 * behave the same in every browser.
 *
 * LumitronShare.decode(text) -> {w, h, loops, delayMs, palette: [[r,g,b]...], frames: [Uint8Array(w*h)...]}
 * or throws ShareCodeError.
 */
(function (root) {
  "use strict";

  var MAX_INPUT_CHARS = 32768, MAX_DATA_CHARS = 22000, MAX_BODY = 16384;
  var B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
  var B64_VAL = Object.create(null);
  for (var bi = 0; bi < 64; bi++) B64_VAL[B64[bi]] = bi;

  function hexPal(s) {
    return s.split(" ").map(function (h) {
      return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
    });
  }
  var BUILTIN = {
    0: hexPal("000000 0000aa 00aa00 00aaaa aa0000 aa00aa aa5500 aaaaaa 555555 5555ff 55ff55 55ffff ff5555 ff55ff ffff55 ffffff"),
    1: Array.from({ length: 16 }, function (_, i) { return [17 * i, 17 * i, 17 * i]; })
  };

  function ShareCodeError(msg) { this.name = "ShareCodeError"; this.message = msg; }
  ShareCodeError.prototype = Object.create(Error.prototype);
  function fail(msg) { throw new ShareCodeError(msg); }

  // --- text -> <data> (SHARECODE.md section 1) ---------------------------------------------------
  function isPreviewPath(p) {
    return p === "/p" || p.endsWith("/p") || p.endsWith("/p/") || p.endsWith("/p/index.html");
  }

  function extractData(text) {
    if (typeof text !== "string") fail("not text");
    if (text.length > MAX_INPUT_CHARS) fail("input too long");
    var s = text.replace(/[ \t\n\r]/g, "");          // exactly these four, never \s
    var low = s.slice(0, 16).toLowerCase();
    if (low.indexOf("http://") === 0 || low.indexOf("https://") === 0) {
      var rest = s.slice(s.indexOf("://") + 3);
      var hashAt = rest.indexOf("#");
      if (hashAt >= 0) {
        var before = rest.slice(0, hashAt), data = rest.slice(hashAt + 1);
        var q = before.indexOf("?");
        var hostpath = q < 0 ? before : before.slice(0, q);
        var slash = hostpath.indexOf("/");
        var host = slash < 0 ? hostpath : hostpath.slice(0, slash);
        var path = slash < 0 ? "" : hostpath.slice(slash);
        if (host && isPreviewPath(path)) s = data;
      }
    } else if (low.indexOf("lumitron://p/") === 0) {
      s = s.slice(13);
      if (s.endsWith("/")) s = s.slice(0, -1);
    }
    if (s.length < 1 || s.length > MAX_DATA_CHARS) fail("bad code length");
    for (var i = 0; i < s.length; i++) if (!(s[i] in B64_VAL)) fail("bad base64");
    return s;
  }

  function b64urlDecode(s) {
    for (var j = 0; j < s.length; j++) if (!(s[j] in B64_VAL)) fail("bad base64");
    var rem = s.length % 4;
    if (rem === 1) fail("bad base64 length");
    var last = B64_VAL[s[s.length - 1]];
    if (rem === 2 && (last & 15)) fail("bad base64 trailing bits");
    if (rem === 3 && (last & 3)) fail("bad base64 trailing bits");
    var out = new Uint8Array(Math.floor(s.length * 6 / 8));
    var acc = 0, bits = 0, o = 0;
    for (var i = 0; i < s.length; i++) {
      acc = ((acc << 6) | B64_VAL[s[i]]) & 0xffffff;
      bits += 6;
      if (bits >= 8) { bits -= 8; out[o++] = (acc >> bits) & 255; }
    }
    return out;
  }

  // --- inflate (RFC 1951), bounded output, exact end ---------------------------------------------
  var LBASE = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258];
  var LEXT = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0];
  var DBASE = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073,
    4097, 6145, 8193, 12289, 16385, 24577];
  var DEXT = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13];
  var CLORDER = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15];

  // Canonical Huffman table (puff style). Same acceptance as zlib's inflate_table: over-subscribed
  // is an error; an incomplete code only when it is a single 1-bit code (and never for code lengths).
  function huffman(lengths, n, isCodeLengths) {
    var count = new Uint16Array(16), sym = new Uint16Array(n), offs = new Uint16Array(16), i, max = 0;
    for (i = 0; i < n; i++) { count[lengths[i]]++; if (lengths[i] > max) max = lengths[i]; }
    count[0] = 0;
    var left = 1;
    for (i = 1; i < 16; i++) { left <<= 1; left -= count[i]; if (left < 0) fail("bad zlib (over-subscribed code)"); }
    if (left > 0 && (isCodeLengths || max !== 1)) {
      if (max !== 0) fail("bad zlib (incomplete code)");
    }
    for (i = 1; i < 15; i++) offs[i + 1] = offs[i] + count[i];
    for (i = 0; i < n; i++) if (lengths[i]) sym[offs[lengths[i]]++] = i;
    return { count: count, sym: sym, empty: max === 0 };
  }

  function inflate(src, start, limit) {
    var pos = start, bitbuf = 0, bitcnt = 0;
    var out = new Uint8Array(limit), olen = 0;

    function need(n) {
      while (bitcnt < n) {
        if (pos >= src.length) fail("bad zlib (truncated)");
        bitbuf |= src[pos++] << bitcnt;
        bitcnt += 8;
      }
    }
    function bits(n) {
      need(n);
      var v = bitbuf & ((1 << n) - 1);
      bitbuf >>>= n; bitcnt -= n;
      return v;
    }
    function decode(h) {
      if (h.empty) fail("bad zlib (empty code used)");
      var code = 0, first = 0, index = 0;
      for (var len = 1; len < 16; len++) {
        code |= bits(1);
        var c = h.count[len];
        if (code - c < first) return h.sym[index + (code - first)];
        index += c; first += c; first <<= 1; code <<= 1;
      }
      fail("bad zlib (bad code)");
    }
    function put(b) {
      if (olen >= limit) fail("body too large");
      out[olen++] = b;
    }
    function codes(lencode, distcode) {
      for (;;) {
        var s = decode(lencode);
        if (s < 256) { put(s); continue; }
        if (s === 256) return;
        s -= 257;
        if (s >= 29) fail("bad zlib (bad length symbol)");
        var len = LBASE[s] + bits(LEXT[s]);
        var d = decode(distcode);
        if (d >= 30) fail("bad zlib (bad distance symbol)");
        var dist = DBASE[d] + bits(DEXT[d]);
        if (dist > olen) fail("bad zlib (distance too far back)");
        for (var k = 0; k < len; k++) put(out[olen - dist]);
      }
    }
    var fixedLen = null, fixedDist = null;
    var last;
    do {
      last = bits(1);
      var type = bits(2);
      if (type === 0) {
        bitbuf = 0; bitcnt = 0;                       // to a byte boundary
        if (pos + 4 > src.length) fail("bad zlib (truncated)");
        var len = src[pos] | (src[pos + 1] << 8), nlen = src[pos + 2] | (src[pos + 3] << 8);
        pos += 4;
        if (len !== (~nlen & 0xffff)) fail("bad zlib (stored length)");
        if (pos + len > src.length) fail("bad zlib (truncated)");
        for (var k = 0; k < len; k++) put(src[pos + k]);
        pos += len;
      } else if (type === 1) {
        if (!fixedLen) {
          var l = new Uint8Array(288), i;
          for (i = 0; i < 144; i++) l[i] = 8;
          for (; i < 256; i++) l[i] = 9;
          for (; i < 280; i++) l[i] = 7;
          for (; i < 288; i++) l[i] = 8;
          fixedLen = huffman(l, 288, false);
          var dl = new Uint8Array(32).fill(5);          // 30, 31 decode but are rejected in codes()
          fixedDist = huffman(dl, 32, false);
        }
        codes(fixedLen, fixedDist);
      } else if (type === 2) {
        var nl = bits(5) + 257, nd = bits(5) + 1, nc = bits(4) + 4;
        if (nl > 286 || nd > 30) fail("bad zlib (bad counts)");
        var cl = new Uint8Array(19);
        for (var j = 0; j < nc; j++) cl[CLORDER[j]] = bits(3);
        var clcode = huffman(cl, 19, true);
        var lens = new Uint8Array(nl + nd), idx = 0;
        while (idx < nl + nd) {
          var sy = decode(clcode), rep, val;
          if (sy < 16) { lens[idx++] = sy; continue; }
          if (sy === 16) { if (idx === 0) fail("bad zlib (repeat with no first)"); val = lens[idx - 1]; rep = 3 + bits(2); }
          else if (sy === 17) { val = 0; rep = 3 + bits(3); }
          else { val = 0; rep = 11 + bits(7); }
          if (idx + rep > nl + nd) fail("bad zlib (too many lengths)");
          while (rep--) lens[idx++] = val;
        }
        if (lens[256] === 0) fail("bad zlib (no end-of-block code)");
        codes(huffman(lens.subarray(0, nl), nl, false), huffman(lens.subarray(nl), nd, false));
      } else {
        fail("bad zlib (bad block type)");
      }
    } while (!last);
    return { out: out.subarray(0, olen), end: pos };       // leftover bits of the last byte are padding
  }

  function adler32(b) {
    var a = 1, s = 0;
    for (var i = 0; i < b.length; i++) { a = (a + b[i]) % 65521; s = (s + a) % 65521; }
    return ((s << 16) | a) >>> 0;
  }

  function inflateZlib(raw, start) {
    if (raw.length - start < 6) fail("bad zlib");
    var cmf = raw[start], flg = raw[start + 1];
    if ((cmf & 15) !== 8 || (cmf >> 4) > 7 || ((cmf << 8) | flg) % 31 || (flg & 0x20)) fail("bad zlib header");
    var r = inflate(raw, start + 2, MAX_BODY);
    if (r.end + 4 > raw.length) fail("bad zlib (truncated)");
    var want = ((raw[r.end] << 24) | (raw[r.end + 1] << 16) | (raw[r.end + 2] << 8) | raw[r.end + 3]) >>> 0;
    if (adler32(r.out) !== want) fail("checksum mismatch");
    if (r.end + 4 !== raw.length) fail("trailing bytes after zlib stream");
    return r.out;
  }

  // --- body -> picture (section 3) ----------------------------------------------------------------
  function parseBody(body) {
    if (body.length > MAX_BODY) fail("body too large");
    if (body.length < 7) fail("bad length");
    var w = body[0], h = body[1], nfr = body[2], loops = body[3], delay = body[4] | (body[5] << 8), pal = body[6];
    if (w < 1 || w > 64 || h < 1 || h > 64) fail("bad size " + w + "x" + h);
    if (nfr < 1 || nfr > 32) fail("bad frame count " + nfr);
    if (nfr === 1) { if (loops || delay) fail("a still picture has loops 0 and delay 0"); }
    else if (delay < 20 || delay > 10000) fail("bad delay");
    var e, palette;
    if (pal >= 1 && pal <= 16) {
      e = pal; palette = [];
      for (var i = 0; i < e; i++) palette.push([body[7 + 3 * i], body[8 + 3 * i], body[9 + 3 * i]]);
    } else if ((pal & 0x80) && BUILTIN[pal & 0x7f]) {
      e = 0; palette = BUILTIN[pal & 0x7f].map(function (c) { return c.slice(); });
    } else fail("bad palette");
    var n = w * h, fsize = (n + 1) >> 1, off = 7 + 3 * e;
    if (body.length !== off + nfr * fsize) fail("bad length");
    var frames = [];
    for (var k = 0; k < nfr; k++) {
      var base = off + k * fsize, f = new Uint8Array(n);
      for (var p = 0; p < n; p++) {
        var b = body[base + (p >> 1)];
        var v = (p & 1) ? (b & 15) : (b >> 4);
        if (v >= palette.length) fail("index out of range");
        f[p] = v;
      }
      if ((n & 1) && (body[base + fsize - 1] & 15)) fail("non-zero padding nibble");
      frames.push(f);
    }
    return { w: w, h: h, loops: loops, delayMs: delay, palette: palette, frames: frames };
  }

  function decodeData(data) {
    var raw = b64urlDecode(data);
    if (raw.length === 0) fail("empty code");
    if (raw[0] !== 1) fail("unknown version " + raw[0]);
    return parseBody(inflateZlib(raw, 1));
  }

  function decode(text) { return decodeData(extractData(text)); }

  // The same shape as Picture.to_dict() in the host module (for the shared vectors)
  function toDict(pic) {
    function hex2(v) { return (v < 16 ? "0" : "") + v.toString(16); }
    return {
      w: pic.w, h: pic.h, frames: pic.frames.length, loops: pic.loops, delay_ms: pic.delayMs,
      palette: pic.palette.map(function (c) { return hex2(c[0]) + hex2(c[1]) + hex2(c[2]); }),
      frames_hex: pic.frames.map(function (f) {
        var s = "";
        for (var i = 0; i < f.length; i += 2) s += ((f[i] << 4) | (i + 1 < f.length ? f[i + 1] : 0)).toString(16).padStart(2, "0");
        return s;
      })
    };
  }

  var api = { decode: decode, extractData: extractData, decodeData: decodeData, toDict: toDict,
    ShareCodeError: ShareCodeError, APP_PREFIX: "lumitron://p/" };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.LumitronShare = api;
})(typeof self !== "undefined" ? self : this);
