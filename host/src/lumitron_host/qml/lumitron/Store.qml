pragma Singleton
import QtQuick

// The daemon's /lumitron state and every call the manager makes; the views bind to it.
QtObject {
    id: store
    property string api: arg("--api", "http://127.0.0.1:49152").replace(/\/+$/, "")
    property bool active: false           // the window is shown: keep polling
    property var st: ({})                 // GET /lumitron/state
    property string stJson: ""
    property bool apiUp: false
    property var scenes: []               // GET /lumitron/scenes, without the hidden `clock` scene
    property string scenesSig: ""
    property string screenState: "off"    // GET /screen .state
    property bool canGrab: false          // GET /screen .can_grab
    property bool saveOnClick: false      // GET /screen .save_on_click
    property int recentKeep: 5            // GET /screen .recent_keep
    property var recentItems: []          // GET /lumitron/recent .items
    property string recentSig: ""
    property string defaultSaveUrl: ""    // GET /lumitron/recent .default_save_url
    property bool imageBusy: false
    property string inspectedKey: arg("--scene", "")  // a scene name, or "overlay:clock"
    property int lastFocusSeq: 0
    property string lastFail: ""          // the switch failure already reported
    property var pollXhr: null            // the state request in flight, its sequence number and start
    property int pollSeq: 0
    property double pollStarted: 0
    property int pcConfigSeq: 0           // newest /config request: older answers are ignored
    property var pcConfig: ({})           // GET /config: the PC app's own settings (config.toml), e.g. corner
    readonly property string corner: typeof pcConfig.corner === "string" ? pcConfig.corner : ""
    property bool updateRequested: false
    property string updateError: ""
    readonly property bool hasUnrevealed: recentItems.some((it) => it && it.revealed === false)
    signal failed(string text)
    signal focusRequested(string tab, string scene)

    function obj(v) { return v !== null && typeof v === "object" && !Array.isArray(v) ? v : {}; }
    readonly property var reported: obj(st.reported)
    readonly property var settings: obj(obj(st.desired).settings)
    readonly property var overlays: obj(obj(obj(st.desired).selection).overlays)
    readonly property var switching: obj(st.switching)
    readonly property var push: obj(st.push)
    readonly property var update: obj(st.update)
    // the panel's chip temperature: { c, max_c, band, max_band ("normal" | "warm" | "hot"), at, warm_c, hot_c }
    readonly property var temp: obj(st.temp)
    // marquee live feed status (UDP 5011 sender): { config_enabled, active, feeds: { weather, alerts, news } }
    readonly property var marquee: obj(st.marquee)
    // GET /lumitron/health (Settings > Panel health, fetched while it is shown): 24 h of
    // { history: [[t, C, heap KB, exec KB]], restart_at, restarts: {"1h", "8h", "24h"}, now, step_s, ... }
    property var health: ({})
    function pollHealth() {
        request("GET", "/lumitron/health", null, function(code, body) {
            if (code === 200 && body) health = body;
        });
    }
    property var phoneQr: ({})
    function pollPhoneQr() {
        request("GET", "/lumitron/phone-qr", null, function(code, body) {
            if (code === 200 && body) phoneQr = body;
        });
    }
    readonly property string updateState: String(update.state || "")
    readonly property string updateVersion: typeof update.available === "string" ? update.available : ""
    readonly property string updateReason: String(update.reason_text || "")
    // the panel's update channel: "stable", "beta", or "" (older firmware / not reported)
    readonly property string updateChannel: update.channel === "stable" || update.channel === "beta" ? update.channel : ""
    property bool channelSaving: false
    readonly property bool updateBusy: updateState === "checking" || updateState === "downloading" || updateState === "installing"
    // automatic installs paused after a rollback (USB "Roll back" or BOOT); a manual "Update now" resumes them
    readonly property bool updateHold: update.hold === true
    // the panel won't install without its main (Molex) power; the user can still choose to update on USB power
    readonly property bool updateNeedsMain: update.reason === "rail usb"
    // "failed" with no version found: the check itself failed (feed unreachable, bad signature), not an install
    readonly property bool checkFailed: updateState === "failed" && updateVersion === ""
    // The PC app's own updates (host_update.py via HostUpdateSource), from /lumitron/state.host_update
    readonly property var hostUpdate: obj(st.host_update)
    readonly property bool hostUpdatesOn: hostUpdate.enabled === true
    readonly property string hostUpdateVersion: typeof hostUpdate.available === "string" ? hostUpdate.available : ""
    readonly property string panelUpdateVersion: updateState === "available" ? updateVersion : ""
    readonly property bool anyUpdate: hostUpdateVersion !== "" || panelUpdateVersion !== ""
    property bool hostChecking: false
    property bool panelChecking: false
    property string hostUpdateMessage: ""     // "run this command" (Linux) or an error
    property bool hostUpdateFailed: false
    readonly property bool panelOnline: Boolean(reported.online)
    // /lumitron/state.pairing: "ok", "none" (no pairing saved on this PC) or "refused" (the panel rejects our token).
    // A panel without a token of its own answers an unpaired PC, so "none" only matters while it's offline.
    readonly property string pairing: String(st.pairing || "")
    readonly property bool needsPairing: apiUp && st.enabled === true
        && (pairing === "refused" || (pairing === "none" && !panelOnline))
    // Another Lumitron answering on the LAN while our paired panel is offline: { device_id, host } or null
    readonly property var unpairedPanel: apiUp && st.enabled === true && !st.suspended && !panelOnline
        && st.unpaired_panel && st.unpaired_panel.device_id ? st.unpaired_panel : null
    // "Seen on USB, not on the network": an in-PC panel always hangs off USB, so this only counts once the panel has
    // been silent on the LAN for USB_GRACE_MS (a reboot or an update takes less), and never mid-update.
    readonly property int usbGraceMs: 60000
    property string usbPort: ""            // the Espressif port seen while the panel is offline
    property double offlineSince: 0
    property double nowMs: 0
    property bool restarting: false
    property string restartMessage: ""
    readonly property bool usbOnly: apiUp && st.enabled === true && !st.suspended && !needsPairing && !unpairedPanel
        && !panelOnline && !updateBusy && usbPort !== "" && offlineSince > 0 && nowMs - offlineSince >= usbGraceMs
    onPanelOnlineChanged: {
        offlineSince = panelOnline ? 0 : Date.now();
        if (panelOnline) { usbPort = ""; restartMessage = ""; }
    }
    function pollUsb() {
        nowMs = Date.now();
        if (offlineSince === 0 && !panelOnline) offlineSince = nowMs;
        request("GET", "/lumitron/setup/ports", null, function(code, body) {
            if (code !== 200) return;
            var esp = (body.ports || []).filter((p) => p.espressif);
            usbPort = esp.length ? esp[0].device : "";
        });
    }
    function restartPanel(hard) {
        if (restarting || !usbPort) return;
        restarting = true;
        restartMessage = hard ? "Hard-restarting the panel…" : "Restarting the panel…";
        var payload = hard ? { "port": usbPort, "hard": true } : { "port": usbPort };
        request("POST", "/lumitron/setup/restart", payload, function(code, body) {
            restarting = false;
            if (code !== 200) { restartMessage = errText(code, body); return; }
            if (hard) {
                restartMessage = (body && body.method === "esptool"
                    ? "Hard-restarted out of bootloader mode."
                    : "Hard-restarted over USB.") + " Give it a minute to rejoin Wi-Fi.";
            } else {
                var b = obj(body.board);
                restartMessage = "Restarted" + (b.reset_cause ? " (it last started after a " + b.reset_cause + " reset)" : "")
                    + ". Give it a minute to rejoin Wi-Fi.";
            }
            offlineSince = Date.now();   // a fresh grace period while it boots
        });
    }
    readonly property bool editable: apiUp && !st.config_error
    readonly property bool clockOn: overlays.clock !== undefined ? Boolean(overlays.clock) : Boolean(obj(reported.overlays).clock)
    readonly property var clockItem: ({ "name": "clock", "title": "Clock", "kind": "overlay", "isOverlay": true,
                                        "thumb": "lumitron_assets/clock.png", "color": "#ffaa5a" })
    readonly property bool marqueeOn: overlays.marquee !== undefined ? Boolean(overlays.marquee) : Boolean(obj(reported.overlays).marquee)
    readonly property var marqueeItem: ({ "name": "marquee", "title": "Marquee", "kind": "overlay", "isOverlay": true,
                                          "thumb": "lumitron_assets/marquee.png", "color": "#ffb43c" })
    // the scene on the panel now (or the one it is switching to): overlays' "this scene" layer
    // (not the hidden full-screen "clock" / "marquee" scenes, nor the hidden "picture" scene)
    readonly property string playingScene: {
        var s = switching.status === "switching" && switching.target ? switching.target : (reported.scene || st.selection || "");
        return (s === "clock" || s === "marquee" || s === "picture") ? "" : s;
    }
    readonly property var inspected: inspectedKey === "overlay:clock" ? clockItem
        : inspectedKey === "overlay:marquee" ? marqueeItem
        : (scenes.find((s) => s.name === inspectedKey) || scenes[0] || null)
    readonly property string status: push.error ? "Push failed: " + push.error
        : !apiUp ? "Lumitron offline"
        : !st.enabled ? "Panel control disabled"
        : st.suspended ? "Suspended"
        : needsPairing ? (usbPort !== "" ? "Connected over USB · needs pairing"
                          : pairing === "refused" ? "Not paired with this panel" : "Not paired yet")
        : unpairedPanel ? "Panel found · needs pairing"
        : usbOnly ? "Seen on USB, not on the network"
        : !panelOnline ? "Searching for panel…"
        : switching.status === "switching" ? "Switching…"
        : (st.device_id || st.host || "panel") + (push.pending ? " · syncing" : "")

    function arg(name, dflt) {
        var a = Qt.application.arguments;
        for (var i = 0; i < a.length; i++) {
            if (a[i] === name && i + 1 < a.length) return String(a[i + 1]);
            if (String(a[i]).indexOf(name + "=") === 0) return String(a[i]).substring(name.length + 1);
        }
        return dflt;
    }
    function switchingTo(name) { return switching.status === "switching" && switching.target === name; }

    // Settings by dotted path ("status_led.states.wifi.n"): read with a default, write as a partial patch.
    function setting(path, dflt) {
        var v = settings;
        path.split(".").forEach((k) => v = obj(v)[k]);
        return v === undefined || v === null ? dflt : v;
    }
    function putSetting(path, val) {
        var keys = path.split("."), patch = {}, o = patch;
        for (var i = 0; i < keys.length - 1; i++) o = o[keys[i]] = {};
        o[keys[keys.length - 1]] = val;
        send("PUT", "/lumitron/settings", patch, false);
    }

    function request(method, path, payload, callback) {
        var xhr = new XMLHttpRequest();
        try {
            xhr.open(method, api + path);
            // QML's XMLHttpRequest allows custom headers and does not send Origin.
            xhr.setRequestHeader("X-Lumitron", "manager");
            xhr.onreadystatechange = function() {
                if (xhr.readyState !== XMLHttpRequest.DONE || !callback) return;
                var body = null;
                try { body = xhr.responseText ? JSON.parse(xhr.responseText) : null; } catch (e) {}
                callback(xhr.status, body);
            };
            if (payload === null || payload === undefined) {
                xhr.send();
            } else {
                xhr.setRequestHeader("Content-Type", "application/json");
                xhr.send(JSON.stringify(payload));
            }
        } catch (e) {
            if (callback) callback(0, null);
        }
        return xhr;
    }

    function errText(code, body) {
        if (code === 0) return "Lumitron isn't running in the background. Try tray menu -> Restart Lumitron (PC app).";
        if (body && body.errors && body.errors.length)
            return body.errors.map((e) => (e.where ? e.where + ": " : "") + e.error).join("; ");
        return body && body.error ? body.error : "HTTP " + code;
    }

    // A change: report its error, take the new state when the route answers with one
    // (/lumitron/select and /lumitron/overlay/clock do, /lumitron/settings does not), re-poll.
    function send(method, path, payload, answersState) {
        request(method, path, payload, function(code, body) {
            if (code !== 200 || (answersState && !body)) failed(errText(code, body));
            else if (answersState) applyState(body);
            poll();
        });
    }

    function applyState(body) {
        var j = JSON.stringify(body);
        if (j !== stJson) { stJson = j; st = body; }      // unchanged: bindings (and clock edits) stay put
        var sw = obj(body.switching);
        var fail = sw.status === "failed" && sw.error ? (sw.target || "") + "|" + sw.error : "";
        if (fail && fail !== lastFail) failed(sw.error);      // each failure is toasted once
        if (fail || sw.status !== "failed") lastFail = fail;  // a new switch re-arms it
        var cur = obj(body.reported).scene || body.selection || "";
        if (inspectedKey === "" && cur && cur !== "clock" && cur !== "marquee") inspectedKey = cur;
        var uf = obj(body.ui_focus);
        var fseq = Number(uf.seq || 0);
        if (fseq > lastFocusSeq) {
            lastFocusSeq = fseq;
            if (typeof uf.scene === "string" && uf.scene) inspectedKey = uf.scene;
            if (typeof uf.tab === "string" && uf.tab) focusRequested(uf.tab, String(uf.scene || ""));
            if (typeof uf.toast === "string" && uf.toast) failed(uf.toast);
            if (inspectedKey === "screen") loadRecent();
        }
        var u = obj(body.update);
        if (u.state === "idle" || u.state === "checking" || u.state === "downloading" || u.state === "installing")
            updateError = "";
    }

    // One state request at a time; one older than 4 s is dropped and its late answer ignored.
    function poll() {
        if (pollXhr !== null) {
            if (Date.now() - pollStarted < 4000) return;
            var stale = pollXhr;
            pollXhr = null;
            pollSeq++;                    // before abort(): its synchronous answer must be ignored
            stale.abort();
        }
        pollStarted = Date.now();
        var seq = ++pollSeq, done = false;
        var x = request("GET", "/lumitron/state", null, function(code, body) {
            done = true;
            if (seq !== pollSeq) return;
            pollXhr = null;
            if (code !== 200 || body === null) { apiUp = false; return; }
            var wasUp = apiUp, wasOnline = panelOnline;
            applyState(body);         // before apiUp: bindings never see "up" with an old state
            apiUp = true;
            if (!wasUp) loadPcConfig();
            if (!wasUp || (!wasOnline && panelOnline)) { loadScenes(); pollScreen(); loadRecent(); }
        });
        if (!done) pollXhr = x;           // a request that failed at once is not in flight
    }

    function loadScenes() {
        request("GET", "/lumitron/scenes", null, function(code, body) {
            if (code !== 200 || !body) return;
            var list = (body.scenes || []).filter((s) => s && s.name && s.name !== "clock" && s.name !== "marquee");
            var sig = JSON.stringify(list.map((s) => [s.name, s.title, s.kind, s.thumb, s.hdr, s.color, s.options]));
            if (sig !== scenesSig) { scenesSig = sig; scenes = list; }  // rebuild the grid only on a change
            if (inspectedKey === "" && list.length > 0) inspectedKey = list[0].name;
        });
    }

    function applyScreen(body) {
        if (!body || typeof body !== "object") return;
        if (typeof body.state === "string") screenState = body.state;
        if (typeof body.can_grab === "boolean") canGrab = body.can_grab;
        if (typeof body.save_on_click === "boolean") saveOnClick = body.save_on_click;
        if (typeof body.recent_keep === "number") recentKeep = body.recent_keep;
    }
    function pollScreen() {
        request("GET", "/screen", null, function(code, body) {
            if (code === 200) applyScreen(body);
        });
    }
    function screenAction(action) {
        request("POST", "/screen", { "action": action }, function(code, body) {
            if (code === 200) applyScreen(body);
            else failed(errText(code, body));
            poll();
        });
    }
    function setScreenConfig(patch) {
        request("POST", "/screen", Object.assign({ "action": "config" }, patch), function(code, body) {
            if (code === 200) { applyScreen(body); loadRecent(); }
            else failed(errText(code, body));
        });
    }
    function applyRecent(body) {
        if (!body || typeof body !== "object") return;
        if (typeof body.default_save_url === "string") defaultSaveUrl = body.default_save_url;
        var list = Array.isArray(body.items) ? body.items : [];
        var sig = JSON.stringify(list);
        if (sig !== recentSig) { recentSig = sig; recentItems = list; }
    }
    function loadRecent() {
        request("GET", "/lumitron/recent", null, function(code, body) {
            if (code === 200) applyRecent(body);
        });
    }
    function grabRecent() {
        request("POST", "/lumitron/recent/grab", {}, function(code, body) {
            if (code === 200 && body) { applyRecent(body.recent); pollScreen(); }
            else failed(errText(code, body));
        });
    }
    function removeRecent(id) {
        request("DELETE", "/lumitron/recent?id=" + encodeURIComponent(id), null, function(code, body) {
            if (code === 200) applyRecent(body);
            else failed(errText(code, body));
        });
    }
    function _openImage(payload) {
        if (imageBusy) return;
        imageBusy = true;
        request("POST", "/lumitron/images/open", payload, function(code, body) {
            imageBusy = false;
            if (code !== 200) failed(errText(code, body));
            poll();
            pollScreen();
            loadRecent();
        });
    }
    function openRecent(id) { _openImage({ "recent_id": id }); }
    function openImagePath(path) { inspectedKey = "screen"; _openImage({ "path": String(path) }); }
    function openImageUrl(url) { inspectedKey = "screen"; _openImage({ "url": String(url) }); }
    function openImageClipboard() { inspectedKey = "screen"; _openImage({ "clipboard": true }); }
    function saveRecent(id, dest, style, surprise, doneCb) {
        request("POST", "/lumitron/images/save", {
            "recent_id": id, "dest": String(dest), "style": style, "surprise": Boolean(surprise)
        }, function(code, body) {
            if (code !== 200) {
                failed(errText(code, body));
                if (doneCb) doneCb(false, body);
            } else if (doneCb) {
                doneCb(true, body);
            }
        });
    }
    function copyRecent(id, style, surprise, doneCb) {
        request("POST", "/lumitron/images/copy", {
            "recent_id": id, "style": style, "surprise": Boolean(surprise)
        }, function(code, body) {
            if (code !== 200) {
                failed(errText(code, body));
                if (doneCb) doneCb(false, body);
            } else if (doneCb) {
                doneCb(true, body);
            }
        });
    }

    // The PC app's settings go through the daemon's /config (applied live, saved to config.toml).
    function loadPcConfig() {
        var seq = ++pcConfigSeq;
        request("GET", "/config", null, function(code, body) {
            if (seq === pcConfigSeq && code === 200 && body && typeof body === "object") pcConfig = body;
        });
    }
    // "top-left" | "top-right" | "bottom-left" | "bottom-right" | "none" (no hot corner, no HUD)
    function setCorner(value) {
        var before = pcConfig, seq = ++pcConfigSeq;
        pcConfig = Object.assign({}, pcConfig, { "corner": value });   // the choice shows at once
        request("GET", "/config?corner=" + encodeURIComponent(value), null, function(code, body) {
            if (seq !== pcConfigSeq) return;
            if (code === 200 && body && typeof body === "object") { pcConfig = body; return; }
            pcConfig = before;
            failed(errText(code, body));
        });
    }

    function selectScene(name) {
        inspectedKey = name;
        if (name === "screen") {          // inspect first; "Start" inside the Screen card opens the selector
            pollScreen();
            loadRecent();
            return;
        }
        if (screenState !== "off") screenAction("stop");
        send("POST", "/lumitron/select", { "scene": name }, true);
    }
    function setClock(show) { send("POST", "/lumitron/select", { "overlay": "clock", "show": show }, true); }
    // scene: "" = the global clock options, else that scene's own (they replace the global ones there)
    function patchClock(changes, scene) {
        send("PUT", "/lumitron/overlay/clock", scene ? Object.assign({ "scene": scene }, changes) : changes, true);
    }
    function sceneClock(name) {          // a scene's own clock options, or null (it uses the global ones)
        var c = obj(obj(settings.scenes)[name]).clock;
        return c !== null && typeof c === "object" ? c : null;
    }
    function setMarquee(show) { send("POST", "/lumitron/select", { "overlay": "marquee", "show": show }, true); }
    function patchMarquee(changes, scene) {
        send("PUT", "/lumitron/overlay/marquee", scene ? Object.assign({ "scene": scene }, changes) : changes, true);
    }
    function sceneMarquee(name) {        // a scene's own marquee overlay options, or null
        var m = obj(obj(settings.scenes)[name]).marquee;
        return m !== null && typeof m === "object" ? m : null;
    }
    function sceneTitle(name) { var s = scenes.find((x) => x.name === name); return s ? s.title || name : name; }
    function setOverride(name, key, val) { send("PUT", "/lumitron/settings", { "scenes": { [name]: { [key]: val } } }, false); }
    function setSceneParam(name, key, val) { send("PUT", "/lumitron/settings", { "scenes": { [name]: { "params": { [key]: val } } } }, false); }
    function resetSceneParams(name) { send("PUT", "/lumitron/settings", { "scenes": { [name]: { "params": null } } }, false); }
    readonly property bool isLandscape: {
        var repOri = obj(reported.orientation);
        if (repOri.landscape !== undefined) return repOri.landscape === true;
        return setting("orientation.landscape", false) === true;
    }
    readonly property int panelCols: Number(reported.cols) > 0 ? Number(reported.cols) : (isLandscape ? 32 : 21)
    readonly property int panelRows: Number(reported.rows) > 0 ? Number(reported.rows) : (isLandscape ? 21 : 32)
    function sceneOrientations(item) {
        return (item && Array.isArray(item.orientations) && item.orientations.length > 0)
            ? item.orientations : ["portrait", "landscape"];
    }
    function sceneSupports(item, ori) {
        return sceneOrientations(item).indexOf(ori) >= 0;
    }
    function sceneCompatible(item) {
        return sceneSupports(item, isLandscape ? "landscape" : "portrait");
    }
    function preview(show, ix, iy, land) {
        var body = show ? { "show": true, "invert_x": ix, "invert_y": iy, "landscape": Boolean(land) } : { "show": false };
        request("POST", "/lumitron/orientation-preview", body, null);
    }
    function setLandscape(next) {
        var land = Boolean(next);
        putSetting("orientation.landscape", land);
        var cur = scenes.find((x) => x.name === st.selection);
        if (cur && !sceneSupports(cur, land ? "landscape" : "portrait")) {
            selectScene(land ? "aurora" : "forest");
        }
    }
    function installUpdate(usbOk) {
        if (updateRequested || updateBusy) return;
        updateRequested = true;
        updateError = "";
        var req = usbOk === true ? { "action": "install", "usb_ok": true } : { "action": "install" };
        request("POST", "/lumitron/update", req, function(code, body) {
            updateRequested = false;
            if (code !== 200 || (body && body.ok === false))
                updateError = (body && (body.message || body.error)) || errText(code, body);
            poll();
        });
    }
    function setHostUpdateChecks(on) {     // Settings toggle: [updates] check_host, applied at once
        hostUpdateMessage = "";
        hostUpdateFailed = false;
        request("POST", "/lumitron/update", { "source": "host", "action": "settings", "check": on === true }, function(code, body) {
            if (code !== 200) failed(errText(code, body));
            poll();
        });
    }
    function checkHostUpdate() {
        if (hostChecking) return;
        hostChecking = true;
        request("POST", "/lumitron/update", { "source": "host", "action": "check" }, function(code, body) {
            hostChecking = false;
            if (code !== 200) failed(errText(code, body));
            poll();
        });
    }
    function installHostUpdate() {
        hostUpdateMessage = "";
        hostUpdateFailed = false;
        request("POST", "/lumitron/update", { "source": "host", "action": "install" }, function(code, body) {
            var b = obj(body);
            hostUpdateFailed = code !== 200 || b.ok === false;
            hostUpdateMessage = String(b.message || b.error || (hostUpdateFailed ? errText(code, body) : ""));
            poll();
        });
    }
    function scheduleHostUpdate() {
        hostUpdateMessage = "";
        hostUpdateFailed = false;
        request("POST", "/lumitron/update", { "source": "host", "action": "schedule" }, function(code, body) {
            var b = obj(body);
            hostUpdateFailed = code !== 200 || b.ok === false;
            hostUpdateMessage = String(b.message || b.error || (hostUpdateFailed ? errText(code, body) : ""));
            poll();
        });
    }
    function checkPanelUpdate() {
        if (panelChecking || updateBusy) return;
        panelChecking = true;
        updateError = "";
        request("POST", "/lumitron/update", { "action": "check" }, function(code, body) {
            panelChecking = false;
            if (code !== 200 || (body && body.ok === false))
                updateError = (body && (body.message || body.error)) || errText(code, body);
            poll();
        });
    }
    function setPanelChannel(ch) {      // Settings: the panel's update channel, then a check on the new feed
        if (channelSaving || updateBusy) return;
        channelSaving = true;
        updateError = "";
        request("POST", "/lumitron/update", { "action": "settings", "channel": ch }, function(code, body) {
            channelSaving = false;
            if (code !== 200 || (body && body.ok === false)) {
                updateError = (body && (body.message || body.error)) || errText(code, body);
                poll();
                return;
            }
            checkPanelUpdate();
        });
    }
    function dismissUpdate() {
        updateError = "";
        send("POST", "/lumitron/update", { "action": "dismiss" }, false);
    }

    readonly property Timer statePoll: Timer {
        interval: (store.switching.status === "switching" || store.updateBusy) ? 250 : 1000
        repeat: true; triggeredOnStart: true; running: store.active; onTriggered: store.poll()
    }
    readonly property Timer usbPoll: Timer {      // only while the panel is missing from the network
        interval: 5000; repeat: true; triggeredOnStart: true
        running: store.active && store.apiUp && store.st.enabled === true && !store.panelOnline
        onTriggered: store.pollUsb()
    }
    readonly property Timer screenPoll: Timer {
        interval: 3000; repeat: true; running: store.active && store.apiUp
        onTriggered: { store.pollScreen(); if (store.inspectedKey === "screen") store.loadRecent(); }
    }
    readonly property Timer revealPoll: Timer {
        interval: 2000; repeat: true; running: store.active && store.apiUp && store.hasUnrevealed
        onTriggered: store.loadRecent()
    }
    readonly property Timer scenesPoll: Timer {
        interval: 15000; repeat: true; running: store.active && store.apiUp
        onTriggered: { store.loadScenes(); store.loadPcConfig(); }   // the tray may have moved the corner
    }
}
