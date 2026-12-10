/* Preview page: decode location.hash, draw it, offer "Send to Lumitron" and "Copy code".
 * Rules (SHARECODE.md section 8): text only (no innerHTML), and the lumitron:// link is built
 * only from data that decoded. */
(function () {
  "use strict";
  var S = window.LumitronShare;
  var $ = function (id) { return document.getElementById(id); };
  var timer = null;

  function show(id) {
    ["ok", "bad", "none"].forEach(function (s) { $(s).hidden = s !== id; });
  }

  function render(pic) {
    var scale = Math.max(4, Math.min(16, Math.floor(320 / Math.max(pic.w, pic.h))));
    var cv = $("view"), ctx = cv.getContext("2d");
    cv.width = pic.w * scale; cv.height = pic.h * scale;
    cv.style.width = cv.width + "px";
    var gap = scale >= 6 ? 1 : 0;                       // LED-like dots
    var k = 0;
    function frame() {
      var f = pic.frames[k];
      ctx.fillStyle = "#000"; ctx.fillRect(0, 0, cv.width, cv.height);
      for (var y = 0; y < pic.h; y++) {
        for (var x = 0; x < pic.w; x++) {
          var c = pic.palette[f[y * pic.w + x]];
          ctx.fillStyle = "rgb(" + c[0] + "," + c[1] + "," + c[2] + ")";
          ctx.fillRect(x * scale + gap, y * scale + gap, scale - 2 * gap, scale - 2 * gap);
        }
      }
      k = (k + 1) % pic.frames.length;
    }
    if (timer) clearInterval(timer);
    frame();
    if (pic.frames.length > 1) timer = setInterval(frame, pic.delayMs);
  }

  function load() {
    if (timer) { clearInterval(timer); timer = null; }
    $("send").href = "#";
    $("copy").onclick = null;
    var text = location.hash.slice(1);
    if (!text) { show("none"); return; }
    var data, pic;
    try {
      data = S.extractData(text);
      pic = S.decodeData(data);
    } catch (e) {
      $("error").textContent = "This picture code is damaged (" + (e && e.message ? e.message : "unknown error") + ").";
      show("bad");
      return;
    }
    render(pic);
    var n = pic.frames.length;
    $("meta").textContent = pic.w + " × " + pic.h + " pixels, " + (n > 1
      ? n + " frames, " + pic.delayMs + " ms each" + (pic.loops ? ", plays " + pic.loops + "×" : "")
      : "still picture") + ", " + pic.palette.length + " colours";
    $("send").href = S.APP_PREFIX + data;               // data passed the alphabet check and decoded
    $("copy").onclick = function () {
      var btn = $("copy");
      var done = function (ok) { btn.textContent = ok ? "Copied" : "Copy failed"; setTimeout(function () { btn.textContent = "Copy code"; }, 1500); };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(shareText(data)).then(function () { done(true); }, function () { done(false); });
      } else done(false);
    };
    show("ok");
  }

  // A clean preview link on the web, else the bare code (file://, a nested lumitron:// hash, ...)
  function shareText(data) {
    return /^https?:$/.test(location.protocol) ? location.origin + location.pathname + "#" + data : data;
  }

  window.addEventListener("hashchange", load);
  load();
})();
