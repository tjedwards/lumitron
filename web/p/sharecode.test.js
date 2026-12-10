#!/usr/bin/env node
/* node web/p/sharecode.test.js  -- the shared share-code vectors through the preview's decoder. */
"use strict";
var fs = require("fs"), path = require("path");
var S = require("./sharecode.js"), run = require("./vectors_check.js");
var vectors = JSON.parse(fs.readFileSync(path.join(__dirname, "../../protocol/fixtures/sharecode/vectors.json"), "utf8"));
var r = run(S, vectors);
r.failed.forEach(function (m) { console.log("FAIL " + m); });
console.log(r.passed + " passed, " + r.failed.length + " failed");
process.exit(r.failed.length ? 1 : 0);
