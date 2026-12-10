(function () {
  "use strict";
  var out = document.getElementById("result"), log = document.getElementById("log");
  // ?vectors=<file in this folder> runs another file of the same shape (e.g. a local parity corpus)
  var alt = new URLSearchParams(location.search).get("vectors");
  var url = alt && /^[\w.-]+\.json$/.test(alt) ? alt : "../../protocol/fixtures/sharecode/vectors.json";
  fetch(url).then(function (r) { return r.json(); }).then(function (v) {
    var r = window.runShareVectors(window.LumitronShare, v);
    out.textContent = (r.failed.length ? "FAIL: " : "PASS: ") + r.passed + " passed, " + r.failed.length + " failed";
    out.className = r.failed.length ? "error" : "";
    log.textContent = r.failed.join("\n");
    document.title = out.textContent;
  }).catch(function (e) { out.textContent = "could not load vectors: " + e; out.className = "error"; });
})();
