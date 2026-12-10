/* Runs protocol/fixtures/sharecode/vectors.json (valid + invalid) through sharecode.js.
 * Used by test.html (browser) and sharecode.test.js (node). Returns {passed, failed: [msg...]}. */
(function (root) {
  "use strict";
  function run(S, vectors) {
    var failed = [], passed = 0;
    vectors.valid.forEach(function (c) {
      try {
        var got = S.toDict(S.decode(c.text));
        var want = { w: c.w, h: c.h, frames: c.frames, loops: c.loops, delay_ms: c.delay_ms,
          palette: c.palette, frames_hex: c.frames_hex };
        if (JSON.stringify(got) !== JSON.stringify(want)) failed.push("valid/" + c.name + ": decoded differently");
        else passed++;
      } catch (e) { failed.push("valid/" + c.name + ": threw " + e.message); }
    });
    vectors.invalid.forEach(function (c) {
      try { S.decode(c.text); failed.push("invalid/" + c.name + ": accepted (" + c.why + ")"); }
      catch (e) {
        if (e instanceof S.ShareCodeError) passed++;
        else failed.push("invalid/" + c.name + ": wrong error " + e);
      }
    });
    return { passed: passed, failed: failed };
  }
  if (typeof module !== "undefined" && module.exports) module.exports = run;
  else root.runShareVectors = run;
})(typeof self !== "undefined" ? self : this);
