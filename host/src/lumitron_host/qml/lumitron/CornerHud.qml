import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Corner Park HUD (shared body). Launched through a wrapper that places it in the parking corner
// (`--corner=bottom-left|bottom-right|top-left|top-right`, [corner] position):
// ../../corner_popup.qml (KDE layer-shell) or ../plain/corner_popup.qml (PySide6 host).
Window {
    id: win

    property int daemonPort: parsePortArg(Qt.application.arguments, 49152)
    // Set as an initial property by the tray app's in-process HUD (ui/inproc_hud.py); else from argv.
    property string corner: parseCornerArg(Qt.application.arguments)
    property string cornerChoice: corner
    readonly property bool cornerTop: corner.indexOf("top") === 0
    readonly property bool cornerRight: corner.indexOf("right") > 0
    property bool expanded: false
    property bool displayConfigOpen: false
    property bool dispLoading: false
    property bool dispSaving: false
    property bool dispPairing: false
    property string dispError: ""
    property string dispInfo: ""
    property bool dispTvPaired: false
    property var dispDdcMonitors: []
    property string dispBackend: "auto"
    property string dispDdcMonitor: ""
    property string dispDdcProfile: ""
    property string dispDdcBrightness: "auto"
    property string dispTvIp: ""
    property string dispTvMac: ""
    property string dispTvInput: ""
    property bool dispTvSsl: true
    property string dispTvWol: "255.255.255.255"
    property bool dispWakeBoot: true
    property bool dispSwitchInput: true
    property bool dispInputAware: true
    property bool dispOffSuspend: true
    property bool dispOffShutdown: true
    property bool dispBlankLock: true
    property bool dispWakePointer: true
    property bool hovered: false
    property int dimPercent: 30
    property int idleSeconds: 300
    property bool syncReady: false

    // Live LG C6 & display status fields
    property bool tvConnected: false
    property string tvIp: ""
    property string currentAppId: ""
    property int tvVolume: 0
    property bool tvMuted: false
    property bool hasVolume: false
    property int parkedSeconds: 0
    property string displaySummary: ""
    property string displayBackend: ""
    property var displayCaps: []
    readonly property bool hasTvBackend: displayBackend === "lg_webos"   // the TV card, volume, idle-off and standby are webOS-only

    function hasDisplayCap(cap) {
        return Array.isArray(displayCaps) && displayCaps.indexOf(cap) >= 0;
    }

    // PipeWire audio output quick-switch state
    property string defaultSink: ""
    property bool defaultSinkMuted: false
    property string editingSinkName: ""

    // Bluetooth adapter state
    property bool btAvailable: false
    property bool btEnabled: false
    property int btConnectedCount: 0

    // Lumitron screen mirror state ("off" | "starting" | "selecting" | "streaming")
    property bool screenAvailable: true
    property string screenState: "off"
    property bool screenPaused: false
    property string screenError: ""
    property bool screenDismissHud: true
    property bool keepAwake: true

    // Lumitron panel (the `lumitron` object in /status). The icon is shown whenever the
    // coordinator control is enabled, even before a panel is found (the manager still edits
    // lumitron.json then); right-click toggles screen mirror and shows an active ring/badge.
    property bool lumitronAvailable: false
    property bool lumitronHasPanel: false
    property string lumitronSceneTitle: ""
    property string lumitronWhy: ""
    property string lumitronError: ""
    property bool lumitronBusy: false
    // "PC app v0.6.0 · panel v0.5.2" when updates are waiting (/status .updates): red dot on the icon
    property string updatesText: ""
    // Set once the manager opened from here: stop holding the HUD so it goes away.
    property bool dismissing: false

    // KDE's normal brightness (0-100, -1 until known): the range slider's right handle.
    property int normalBrightness: -1

    // Live brightness readout (fast-polled from /dim-state). The number counts down from KDE's
    // normal brightness to the parked level when the dim lands and snaps back up when it lifts.
    property bool dimApplied: false
    property int appliedDim: 100
    property int appliedNormal: 100
    property bool dimPollBusy: false
    property bool dimStateKnown: false
    property real shownDim: 100
    // Always shown once known: KDE's normal brightness, or the parked level while dimmed.
    property bool dimReadoutVisible: dimStateKnown
    onDimAppliedChanged: animateDim()
    onAppliedDimChanged: animateDim()
    onAppliedNormalChanged: {
        if (win.dimApplied) return;
        if (dimAnim.running) animateDim();  // rising: retarget to the new normal
        else win.shownDim = win.appliedNormal;
    }

    function animateDim() {
        if (!win.dimStateKnown) return;
        var target = win.dimApplied ? win.appliedDim : win.appliedNormal;
        if (Math.abs(target - win.shownDim) < 0.5 && !dimAnim.running) return;
        dimAnim.stop();
        // Race down as the dim lands; snap back up quickly when it lifts.
        var falling = target < win.shownDim;
        dimAnim.to = target;
        dimAnim.duration = falling ? 750 : 260;
        dimAnim.easing.type = falling ? Easing.OutCubic : Easing.OutQuad;
        dimAnim.start();
    }

    NumberAnimation {
        id: dimAnim
        target: win
        property: "shownDim"
    }

    property int baseCompactWidth: (parkedSeconds >= 60 ? 168 : 134)
        + (btAvailable ? 30 : 0)
        + (lumitronAvailable ? 30 : 0)
    property int compactQuickWidth: 0
    property int cardWidth: expanded
        ? 348
        : (quickSinksModel.count > 0 ? Math.max(baseCompactWidth, compactQuickWidth) : baseCompactWidth)
    property int cardHeight: Math.max(42, Math.ceil(mainLayout.implicitHeight) + 20)

    width: cardWidth + 14
    height: cardHeight + 14
    color: "transparent"
    visible: true
    flags: Qt.FramelessWindowHint

    ListModel {
        id: audioSinksModel
    }

    ListModel {
        id: quickSinksModel
    }

    function parseCornerArg(args) {
        var ok = ["bottom-left", "bottom-right", "top-left", "top-right"];
        for (var i = 0; i < args.length; i++) {
            var a = String(args[i]);
            var raw = "";
            if (a === "--corner" && i + 1 < args.length) raw = String(args[i + 1]);
            else if (a.indexOf("--corner=") === 0) raw = a.substring(9);
            if (ok.indexOf(raw) >= 0) return raw;
        }
        return "bottom-left";
    }

    function parsePortArg(args, dflt) {
        for (var i = 0; i < args.length; i++) {
            var a = String(args[i]);
            var raw = "";
            if (a === "--port" && i + 1 < args.length) raw = String(args[i + 1]);
            else if (a.indexOf("--port=") === 0) raw = a.substring(7);
            if (raw) {
                var n = parseInt(raw, 10);
                if (n > 0 && n <= 65535) return n;
            }
        }
        return dflt;
    }

    function formatAppId(appId) {
        if (!appId) return "Unknown";
        if (appId.indexOf("com.webos.app.hdmi") === 0) {
            return "HDMI " + appId.substring("com.webos.app.hdmi".length);
        }
        return appId.replace("com.webos.app.", "");
    }

    function formatDuration(secs) {
        if (secs < 60) return "";
        var mins = Math.floor(secs / 60);
        if (mins < 60) return mins + "m";
        var hrs = Math.floor(mins / 60);
        return hrs + "h " + (mins % 60) + "m";
    }

    function httpGet(path, callback) {
        try {
            var xhr = new XMLHttpRequest();
            xhr.open("GET", "http://127.0.0.1:" + win.daemonPort + path);
            xhr.setRequestHeader("X-Lumitron", "hud");
            xhr.onreadystatechange = function() {
                if (xhr.readyState === XMLHttpRequest.DONE && callback) {
                    callback(xhr.status, xhr.responseText);
                }
            };
            xhr.send();
        } catch (e) {
            console.warn("LG_C6_HUD:", e);
        }
    }

    function httpPost(path, payload, callback) {
        httpJson("POST", path, payload, callback);
    }

    function httpJson(method, path, payload, callback) {
        try {
            var xhr = new XMLHttpRequest();
            xhr.open(method, "http://127.0.0.1:" + win.daemonPort + path);
            xhr.setRequestHeader("X-Lumitron", "hud");
            xhr.onreadystatechange = function() {
                if (xhr.readyState === XMLHttpRequest.DONE && callback) {
                    callback(xhr.status, xhr.responseText);
                }
            };
            if (payload === null || payload === undefined) {
                xhr.send();
            } else {
                xhr.setRequestHeader("Content-Type", "application/json");
                xhr.send(JSON.stringify(payload));
            }
        } catch (e) {
            console.warn("LG_C6_HUD:", e);
            if (callback) callback(0, "");
        }
    }

    function applyDisplayConfig(body) {
        if (!body || typeof body !== "object") return;
        win.dispTvPaired = body.tv_paired === true;
        win.dispDdcMonitors = Array.isArray(body.ddc_monitors) ? body.ddc_monitors : [];
        var d = body.display || {};
        win.dispBackend = String(d.backend || "auto");
        win.dispDdcMonitor = String(d.monitor || "");
        win.dispDdcProfile = String(d.profile || "");
        win.dispDdcBrightness = String(d.ddc_brightness || "auto");
        var t = body.tv || {};
        win.dispTvIp = String(t.ip || "");
        win.dispTvMac = String(t.mac || "");
        win.dispTvInput = String(t.pc_input || "");
        win.dispTvSsl = t.use_ssl !== false;
        win.dispTvWol = String(t.wol_broadcast || "255.255.255.255");
        var p = body.power || {};
        win.dispWakeBoot = p.wake_on_boot !== false;
        win.dispSwitchInput = p.switch_input_on_wake !== false;
        win.dispInputAware = p.input_aware !== false;
        win.dispOffSuspend = p.power_off_on_suspend !== false;
        win.dispOffShutdown = p.power_off_on_shutdown !== false;
        win.dispBlankLock = p.screen_off_on_lock !== false;
        win.dispWakePointer = p.wake_on_pointer_when_off !== false;
    }

    function toggleDisplayConfig() {
        if (win.displayConfigOpen) {
            win.displayConfigOpen = false;
            return;
        }
        win.displayConfigOpen = true;
        win.dispError = "";
        win.dispInfo = "";
        win.dispLoading = true;
        httpJson("GET", "/lumitron/display", null, function(status, text) {
            win.dispLoading = false;
            if (status !== 200) {
                win.dispError = "Could not load display settings.";
                return;
            }
            try {
                win.applyDisplayConfig(JSON.parse(text));
            } catch (e) {
                win.dispError = "Could not parse display settings.";
            }
        });
    }

    function saveDisplayConfig() {
        win.dispSaving = true;
        win.dispError = "";
        win.dispInfo = "";
        httpJson("PUT", "/lumitron/display", {
            display: {
                backend: win.dispBackend,
                monitor: win.dispDdcMonitor.trim(),
                profile: win.dispDdcProfile.trim(),
                ddc_brightness: win.dispDdcBrightness
            },
            tv: {
                ip: win.dispTvIp.trim(),
                mac: win.dispTvMac.trim(),
                pc_input: win.dispTvInput.trim(),
                use_ssl: win.dispTvSsl,
                wol_broadcast: win.dispTvWol.trim() || "255.255.255.255"
            },
            power: {
                wake_on_boot: win.dispWakeBoot,
                switch_input_on_wake: win.dispSwitchInput,
                input_aware: win.dispInputAware,
                power_off_on_suspend: win.dispOffSuspend,
                power_off_on_shutdown: win.dispOffShutdown,
                screen_off_on_lock: win.dispBlankLock,
                wake_on_pointer_when_off: win.dispWakePointer
            }
        }, function(status, text) {
            win.dispSaving = false;
            var body = null;
            try { body = text ? JSON.parse(text) : null; } catch (e) {}
            if (status !== 200 || !body) {
                win.dispError = (body && body.error) ? String(body.error) : "Could not save settings.";
                return;
            }
            win.applyDisplayConfig(body);
            win.dispInfo = "Saved.";
            win.loadStatus();
        });
    }

    function pairDisplayTv() {
        if (win.dispTvIp.trim() === "") {
            win.dispError = "Enter the TV IP address first.";
            return;
        }
        win.dispPairing = true;
        win.dispError = "";
        win.dispInfo = "Accept the pairing prompt on your TV with the remote…";
        httpJson("POST", "/lumitron/display/pair", {
            ip: win.dispTvIp.trim(),
            mac: win.dispTvMac.trim(),
            use_ssl: win.dispTvSsl
        }, function(status, text) {
            win.dispPairing = false;
            var body = null;
            try { body = text ? JSON.parse(text) : null; } catch (e) {}
            if (status !== 200 || !body) {
                win.dispInfo = "";
                win.dispError = (body && body.error) ? String(body.error) : "TV pairing failed.";
                return;
            }
            win.applyDisplayConfig(body);
            var label = body.model ? ("Paired with " + body.model) : "Paired with TV";
            win.dispInfo = body.pc_input ? (label + " (" + body.pc_input + ").") : (label + ".");
            win.loadStatus();
        });
    }

    function setCornerPosition(choice) {
        win.cornerChoice = choice;
        if (choice !== "none") {
            win.corner = choice;
        }
        win.applyConfig({ "corner": choice });
        if (choice === "none") {
            win.setExpanded(false);
        }
    }

    function applyAudioState(audio) {
        if (!audio) return;
        win.defaultSink = audio.default_sink || "";
        if (audio.default_muted !== undefined && audio.default_muted !== null) {
            win.defaultSinkMuted = !!audio.default_muted;
        }

        var sinks = audio.sinks || [];
        var sameSinks = (audioSinksModel.count === sinks.length);
        if (sameSinks) {
            for (var i = 0; i < sinks.length; ++i) {
                if (audioSinksModel.get(i).sinkName !== sinks[i].name) {
                    sameSinks = false;
                    break;
                }
            }
        }

        if (sameSinks) {
            for (var j = 0; j < sinks.length; ++j) {
                var s = sinks[j];
                audioSinksModel.setProperty(j, "description", s.description || s.name);
                audioSinksModel.setProperty(j, "defaultLabel", s.default_label || s.name);
                audioSinksModel.setProperty(j, "label", s.label || s.default_label || s.name);
                audioSinksModel.setProperty(j, "selected", !!s.selected);
                audioSinksModel.setProperty(j, "active", !!s.active);
                if (win.editingSinkName !== s.name) {
                    audioSinksModel.setProperty(j, "customLabel", s.custom_label || "");
                }
            }
        } else {
            audioSinksModel.clear();
            for (var k = 0; k < sinks.length; ++k) {
                var item = sinks[k];
                audioSinksModel.append({
                    sinkName: item.name || "",
                    description: item.description || item.name || "",
                    defaultLabel: item.default_label || item.name || "",
                    customLabel: item.custom_label || "",
                    label: item.label || item.default_label || item.name || "",
                    selected: !!item.selected,
                    active: !!item.active
                });
            }
        }

        var quick = audio.quick_sinks || [];
        var sameQuick = (quickSinksModel.count === quick.length);
        if (sameQuick) {
            for (var q = 0; q < quick.length; ++q) {
                if (quickSinksModel.get(q).sinkName !== quick[q].name) {
                    sameQuick = false;
                    break;
                }
            }
        }

        var totalPillW = 0;
        if (sameQuick) {
            for (var m = 0; m < quick.length; ++m) {
                var qLabel = quick[m].label || quick[m].default_label || quick[m].name;
                quickSinksModel.setProperty(m, "label", qLabel);
                quickSinksModel.setProperty(m, "active", !!quick[m].active);
                totalPillW += Math.min(136, Math.max(46, Math.ceil(qLabel.length * 6.4) + 26));
            }
        } else {
            quickSinksModel.clear();
            for (var n = 0; n < quick.length; ++n) {
                var qItem = quick[n];
                var lbl = qItem.label || qItem.default_label || qItem.name || "";
                quickSinksModel.append({
                    sinkName: qItem.name || "",
                    label: lbl,
                    active: !!qItem.active
                });
                totalPillW += Math.min(136, Math.max(46, Math.ceil(lbl.length * 6.4) + 26));
            }
        }

        if (quick.length > 0) {
            totalPillW += (quick.length - 1) * 5 + 28 + 22;
            win.compactQuickWidth = Math.min(340, totalPillW);
        } else {
            win.compactQuickWidth = 0;
        }
    }

    function toggleAudioMute() {
        var nextMuted = !win.defaultSinkMuted;
        win.defaultSinkMuted = nextMuted;
        httpPost("/audio/mute", { muted: nextMuted }, function(status, text) {
            if (status === 200) {
                try {
                    win.applyAudioState(JSON.parse(text));
                } catch (e) {}
            }
        });
    }

    function applyBluetoothState(bt) {
        if (!bt) return;
        win.btAvailable = !!bt.available;
        win.btEnabled = !!bt.enabled;
        win.btConnectedCount = bt.connected_count || 0;
    }

    function toggleBluetooth() {
        var nextEnabled = !win.btEnabled;
        win.btEnabled = nextEnabled;
        httpPost("/bluetooth", { enabled: nextEnabled }, function(status, text) {
            if (status === 200) {
                try {
                    win.applyBluetoothState(JSON.parse(text));
                } catch (e) {}
            }
        });
    }

    function applyScreenState(sc) {
        if (!sc) return;
        win.screenAvailable = (sc.available !== undefined) ? !!sc.available : true;
        win.screenState = sc.state || "off";
        win.screenPaused = !!sc.paused;
        win.screenError = sc.error || "";
        if (sc.dismiss_hud_on_select !== undefined) win.screenDismissHud = !!sc.dismiss_hud_on_select;
    }

    function applyLumitronState(b) {
        // No `lumitron` object (older daemon) or the coordinator control disabled: hide the icon.
        win.lumitronAvailable = !!(b && b.enabled);
        if (!win.lumitronAvailable) return;
        win.lumitronHasPanel = !!b.host;
        // Right after switching, keep the last scene instead of flashing "unknown scene".
        if (b.host && !b.scene && win.lumitronSceneTitle) return;
        win.lumitronSceneTitle = b.scene_title || b.scene || "";
        win.lumitronWhy = b.why || "";
    }

    // Two short lines: what the panel shows, then what the clicks do.
    function lumitronTooltip() {
        var head;
        if (win.lumitronError) {
            head = win.lumitronError;
        } else if (win.screenError) {
            head = "Mirror: " + win.screenError;
        } else if (win.screenState === "streaming") {
            head = win.screenPaused ? "Mirror paused" : "Mirroring";
        } else if (win.screenState === "selecting") {
            head = "Picking a region…";
        } else if (win.screenState === "starting") {
            head = "Starting mirror…";
        } else if (!win.lumitronHasPanel) {
            return "No panel found\nClick: scenes";
        } else {
            head = win.lumitronSceneTitle || "Unknown scene";
        }
        return (win.updatesText ? "Update " + win.updatesText + "\n" : "")
            + head + "\nClick: scenes · Right-click: mirror";
    }

    function openLumitronManager() {
        if (win.lumitronBusy) return;
        win.lumitronBusy = true;
        win.lumitronError = "";
        httpPost("/lumitron/ui", { tab: "scenes" }, function(status, text) {
            win.lumitronBusy = false;
            if (status === 200) {
                // Same as leaving the HUD: drop the hold so the daemon hides it shortly.
                win.dismissing = true;
                win.expanded = false;
                win.updateHold();
                dismissFallback.restart();
            } else {
                var msg = "";
                try { msg = JSON.parse(text).error || ""; } catch (e) {}
                win.lumitronError = msg || (status === 0 ? "Lumitron isn't responding" : ("error " + status));
                lumitronErrorExpiry.restart();
            }
        });
    }

    function lumitronToggleScreen() {
        if (win.lumitronBusy || (!win.lumitronHasPanel && win.screenState === "off")) return;
        win.lumitronBusy = true;
        win.lumitronError = "";
        if (win.screenState === "off") win.screenState = "starting";
        httpPost("/screen", { action: "toggle" }, function(status, text) {
            win.lumitronBusy = false;
            if (status === 200) {
                try {
                    win.applyScreenState(JSON.parse(text));
                } catch (e) {}
            } else {
                var msg = "";
                try { msg = JSON.parse(text).error || ""; } catch (e) {}
                win.lumitronError = msg || (status === 0 ? "Lumitron isn't responding" : ("error " + status));
                lumitronErrorExpiry.restart();
            }
            // The panel switches within a control tick; refresh once it has reported back.
            lumitronRefresh.restart();
        });
    }

    function selectAudioSink(sinkName) {
        if (!sinkName) return;
        win.defaultSink = sinkName;
        win.defaultSinkMuted = false;
        for (var i = 0; i < audioSinksModel.count; ++i) {
            audioSinksModel.setProperty(i, "active", audioSinksModel.get(i).sinkName === sinkName);
        }
        for (var j = 0; j < quickSinksModel.count; ++j) {
            quickSinksModel.setProperty(j, "active", quickSinksModel.get(j).sinkName === sinkName);
        }
        httpPost("/audio/select", { sink: sinkName }, function(status, text) {
            if (status === 200) {
                try {
                    win.applyAudioState(JSON.parse(text));
                } catch (e) {}
            }
        });
    }

    function toggleAudioPin(sinkName, nextSelected) {
        if (!sinkName) return;
        for (var i = 0; i < audioSinksModel.count; ++i) {
            if (audioSinksModel.get(i).sinkName === sinkName) {
                audioSinksModel.setProperty(i, "selected", !!nextSelected);
                break;
            }
        }
        httpPost("/audio/config", { sink: sinkName, selected: !!nextSelected }, function(status, text) {
            if (status === 200) {
                try {
                    win.applyAudioState(JSON.parse(text));
                } catch (e) {}
            }
        });
    }

    function saveAudioLabel(sinkName, rawLabel) {
        if (!sinkName) return;
        var trimmed = (rawLabel || "").trim();
        for (var i = 0; i < audioSinksModel.count; ++i) {
            if (audioSinksModel.get(i).sinkName === sinkName) {
                if ((audioSinksModel.get(i).customLabel || "") === trimmed) {
                    return;
                }
                audioSinksModel.setProperty(i, "customLabel", trimmed);
                var eff = trimmed.length > 0 ? trimmed : audioSinksModel.get(i).defaultLabel;
                audioSinksModel.setProperty(i, "label", eff);
                break;
            }
        }
        httpPost("/audio/config", { sink: sinkName, label: trimmed }, function(status, text) {
            if (status === 200) {
                try {
                    win.applyAudioState(JSON.parse(text));
                } catch (e) {}
            }
        });
    }

    function loadConfig() {
        httpGet("/config", function(status, text) {
            if (status === 200) {
                try {
                    var data = JSON.parse(text);
                    if (data.dim_percent !== undefined) win.dimPercent = data.dim_percent;
                    if (data.normal_brightness !== undefined && data.normal_brightness !== null) {
                        win.normalBrightness = data.normal_brightness;
                    }
                    if (data.idle_screen_off_s !== undefined) win.idleSeconds = data.idle_screen_off_s;
                    if (data.screen_dismiss_hud !== undefined) win.screenDismissHud = !!data.screen_dismiss_hud;
                    if (data.keep_awake !== undefined) win.keepAwake = !!data.keep_awake;
                    if (typeof data.corner === "string" && data.corner.length > 0) win.cornerChoice = data.corner;
                    win.syncReady = true;
                } catch (e) {}
            }
        });
    }

    function loadStatus() {
        httpGet("/status", function(status, text) {
            if (status === 200) {
                try {
                    var s = JSON.parse(text);
                    win.tvConnected = !!s.tv_connected;
                    if (s.tv_ip) win.tvIp = s.tv_ip;
                    win.currentAppId = s.current_app_id || "";
                    if (s.tv_volume !== null && s.tv_volume !== undefined) {
                        win.tvVolume = s.tv_volume;
                        win.hasVolume = true;
                    }
                    if (s.tv_muted !== null && s.tv_muted !== undefined) {
                        win.tvMuted = !!s.tv_muted;
                    }
                    win.parkedSeconds = s.parked_seconds || 0;
                    win.displayBackend = s.display_backend || "";
                    win.displayCaps = Array.isArray(s.display_caps) ? s.display_caps : [];

                    var d = s.display || {};
                    var parts = [];
                    if (d.resolution) parts.push(d.resolution);
                    if (d.refresh_hz) parts.push(d.refresh_hz + "Hz");
                    if (d.hdr) parts.push("HDR");
                    win.displaySummary = parts.join(" · ");
                    // Brightness keys / the Plasma applet may have moved it; don't fight a drag.
                    if (s.normal_brightness !== null && s.normal_brightness !== undefined
                            && !dimSlider.second.pressed) {
                        win.normalBrightness = s.normal_brightness;
                    }

                    if (s.audio) {
                        win.applyAudioState(s.audio);
                    }
                    if (s.bluetooth) {
                        win.applyBluetoothState(s.bluetooth);
                    }
                    if (s.screen) {
                        win.applyScreenState(s.screen);
                    }
                    win.applyLumitronState(s.lumitron);
                    var up = s.updates || {};
                    var parts = [];
                    if (up.host) parts.push("PC app v" + up.host);
                    if (up.panel) parts.push("panel v" + up.panel);
                    win.updatesText = parts.join(" · ");
                } catch (e) {}
            }
        });
    }

    function applyConfig(params) {
        var qs = [];
        for (var k in params) {
            qs.push(encodeURIComponent(k) + "=" + encodeURIComponent(params[k]));
        }
        httpGet("/config?" + qs.join("&"), null);
    }

    function pollDimState() {
        if (win.dimPollBusy) return;
        win.dimPollBusy = true;
        httpGet("/dim-state", function(status, text) {
            win.dimPollBusy = false;
            if (status !== 200) return;
            try {
                var d = JSON.parse(text);
                if (d.normal_brightness !== undefined && d.normal_brightness !== null) {
                    win.appliedNormal = d.normal_brightness;
                }
                if (!win.dimStateKnown) {
                    // First reading: start the readout at the normal level so a dim that
                    // lands next counts down from there.
                    win.shownDim = win.appliedNormal;
                    win.dimStateKnown = true;
                }
                if (d.dim_percent !== undefined) win.appliedDim = d.dim_percent;
                win.dimApplied = !!d.dimmed;
            } catch (e) {}
        });
    }

    // Ordered hold requests: each goes on its own connection, so a quick in-and-out can deliver the release
    // before the hold. The daemon ignores a seq older than the newest; ms-based so a new HUD outranks an old one.
    property real holdSeq: 0

    function updateHold() {
        var hold = !win.dismissing && (win.expanded || win.hovered);
        win.holdSeq = Math.max(win.holdSeq + 1, Date.now());
        httpGet("/popup-hold?hold=" + (hold ? "1" : "0") + "&seq=" + win.holdSeq, null);
    }

    function setExpanded(state) {
        win.expanded = state;
        if (state) {
            loadStatus();
        } else {
            win.editingSinkName = "";
            win.displayConfigOpen = false;
        }
        updateHold();
    }

    Component.onCompleted: {
        loadConfig();
        loadStatus();
        fadeAnim.start();
    }

    Timer {
        id: statusPoll
        interval: 3000
        repeat: true
        running: true
        onTriggered: win.loadStatus()
    }

    Timer {
        id: dimPoll
        interval: 100
        repeat: true
        running: true
        triggeredOnStart: true
        onTriggered: win.pollDimState()
    }

    Timer {
        id: lumitronRefresh
        interval: 1500
        repeat: false
        onTriggered: win.loadStatus()
    }

    // An error shows in the Lumitron tooltip for a while, then the live state again.
    Timer {
        id: lumitronErrorExpiry
        interval: 8000
        repeat: false
        onTriggered: win.lumitronError = ""
    }

    // The daemon keeps the HUD while the pointer is (again) parked in the corner. If it is
    // still here after the dismiss, behave normally again (hover / expand hold it).
    Timer {
        id: dismissFallback
        interval: 2000
        repeat: false
        onTriggered: {
            win.dismissing = false;
            win.updateHold();
        }
    }

    Timer {
        id: dimDebounce
        interval: 60
        repeat: false
        onTriggered: {
            if (win.syncReady) {
                win.applyConfig({ "dim_percent": win.dimPercent });
            }
        }
    }

    Timer {
        id: normalDebounce
        interval: 60
        repeat: false
        onTriggered: {
            if (win.syncReady && win.normalBrightness >= 0) {
                win.applyConfig({ "normal_brightness": win.normalBrightness });
            }
        }
    }

    Timer {
        id: volDebounce
        interval: 80
        repeat: false
        onTriggered: {
            win.httpGet("/tv/volume?level=" + win.tvVolume, null);
        }
    }

    // Invisible corner click target: left-click while parked -> TV Standby (wakes on leave).
    // Cover the full 14px margin strips along the corner's two screen edges outside `card` so dynamic
    // height/width updates (e.g. when quick audio pills load) never strand a stationary corner pointer
    // in dead space.
    MouseArea {      // the vertical screen edge (left, or right)
        x: win.cornerRight ? parent.width - width : 0
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        width: 14
        enabled: win.hasTvBackend && win.hasDisplayCap("standby")
        acceptedButtons: Qt.LeftButton
        onClicked: win.httpGet("/corner-standby", null)
    }

    MouseArea {      // the horizontal screen edge (bottom, or top)
        anchors.left: parent.left
        anchors.right: parent.right
        y: win.cornerTop ? 0 : parent.height - height
        height: 14
        enabled: win.hasTvBackend && win.hasDisplayCap("standby")
        acceptedButtons: Qt.LeftButton
        onClicked: win.httpGet("/corner-standby", null)
    }

    Rectangle {
        id: card
        anchors.fill: parent
        anchors.leftMargin: win.cornerRight ? 0 : 14
        anchors.rightMargin: win.cornerRight ? 14 : 0
        anchors.bottomMargin: win.cornerTop ? 0 : 14
        anchors.topMargin: win.cornerTop ? 14 : 0
        radius: 13
        color: "#EC111318"
        border.color: "#28FFFFFF"
        border.width: 1
        opacity: 0.0

        HoverHandler {
            id: cardHover
            onHoveredChanged: {
                win.hovered = hovered;
                win.updateHold();
            }
        }

        // Hover tracking can miss the pointer leaving a window that appeared under it (the HUD opens beneath
        // the parked pointer): the HUD then keeps its hold, and the dim, after the pointer is gone. Where the
        // host lends the pointer position (in-process HUD on Windows: hudCursor), keep `hovered` in step with it.
        Timer {
            id: hoverCheck
            interval: 150
            repeat: true
            running: typeof hudCursor !== "undefined" && card.visible
            onTriggered: {
                var g = hudCursor.pos();
                var p = card.mapFromGlobal(g.x, g.y);
                var inside = p.x >= 0 && p.y >= 0 && p.x < card.width && p.y < card.height;
                if (inside !== win.hovered) {
                    win.hovered = inside;
                    win.updateHold();
                }
            }
        }

        NumberAnimation {
            id: fadeAnim
            target: card
            property: "opacity"
            from: 0.0
            to: 1.0
            duration: 180
            easing.type: Easing.OutCubic
        }

        Rectangle {
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.leftMargin: 14
            anchors.rightMargin: 14
            height: 1
            color: "#1AFFFFFF"
        }

        ColumnLayout {
            id: mainLayout
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.margins: 10
            spacing: win.expanded ? 10 : 6

            // --- Compact Header Pill Row ---
            RowLayout {
                Layout.fillWidth: true
                spacing: 6

                Text {
                    visible: text.length > 0
                    text: win.formatDuration(win.parkedSeconds)
                    color: "#9CA3AF"
                    font.pixelSize: 12
                    font.weight: Font.Medium
                    Layout.alignment: Qt.AlignVCenter
                }

                Text {
                    text: Math.round(win.shownDim) + "%"
                    color: "#E5E7EB"
                    font.pixelSize: 12
                    font.weight: Font.Medium
                    horizontalAlignment: Text.AlignRight
                    // Fixed width so the counting digits don't nudge the layout.
                    Layout.preferredWidth: 32
                    Layout.alignment: Qt.AlignVCenter
                    opacity: win.dimReadoutVisible ? 1.0 : 0.0
                    Behavior on opacity { NumberAnimation { duration: 220 } }
                }

                Item { Layout.fillWidth: true }

                Rectangle {
                    id: lumitronBtn
                    visible: win.lumitronAvailable
                    property bool mirrorActive: win.screenState !== "off"
                    property bool mirrorLive: win.screenState === "streaming" && !win.screenPaused
                    width: 24
                    height: 24
                    radius: 7
                    color: mirrorActive
                        ? (lumitronArea.containsMouse ? "#4738BDF8" : "#3338BDF8")
                        : (lumitronArea.containsMouse ? "#22FFFFFF" : "transparent")
                    border.color: mirrorActive
                        ? "#38BDF8"
                        : (lumitronArea.containsMouse ? "#28FFFFFF" : "transparent")
                    border.width: mirrorActive ? 1.5 : 1

                    Canvas {
                        id: lumitronIcon
                        anchors.centerIn: parent
                        width: 11
                        height: 15
                        // 3x4 LED panel grid drawn as crisp white and HUD-accent-blue squares.
                        property bool online: win.lumitronHasPanel || lumitronBtn.mirrorActive
                        property bool hovered: lumitronArea.containsMouse
                        onOnlineChanged: requestPaint()
                        onHoveredChanged: requestPaint()
                        onVisibleChanged: if (visible) requestPaint()
                        onPaint: {
                            var ctx = getContext("2d");
                            ctx.clearRect(0, 0, width, height);
                            var blueSquare = online ? "#38BDF8" : (hovered ? "#9938BDF8" : "#6638BDF8");
                            var whiteSquare = online ? "#F1F5F9" : (hovered ? "#9CA3AF" : "#6B7280");
                            for (var r = 0; r < 4; r++) {
                                for (var c = 0; c < 3; c++) {
                                    ctx.fillStyle = ((r + c) % 2 === 0) ? blueSquare : whiteSquare;
                                    ctx.fillRect(0.5 + c * 3.8, 0.5 + r * 3.8, 2.5, 2.5);
                                }
                            }
                        }
                    }

                    // Red dot on the top-left corner: a PC app or panel update is waiting
                    Rectangle {
                        visible: win.updatesText !== ""
                        width: 7
                        height: 7
                        radius: 3.5
                        anchors.top: parent.top
                        anchors.left: parent.left
                        anchors.topMargin: -2
                        anchors.leftMargin: -2
                        color: "#F87171"
                        border.color: "#EC111318"
                        border.width: 1
                    }

                    // Active live indicator dot on the corner while screen mirror is streaming
                    Rectangle {
                        visible: lumitronBtn.mirrorLive
                        width: 6
                        height: 6
                        radius: 3
                        anchors.top: parent.top
                        anchors.right: parent.right
                        anchors.topMargin: -1
                        anchors.rightMargin: -1
                        color: "#38BDF8"
                        border.color: "#EC111318"
                        border.width: 1
                    }

                    SequentialAnimation on opacity {
                        running: win.screenState === "starting"
                        loops: Animation.Infinite
                        NumberAnimation { to: 0.45; duration: 450 }
                        NumberAnimation { to: 1.0; duration: 450 }
                        onRunningChanged: if (!running) lumitronBtn.opacity = win.lumitronBusy ? 0.55 : 1.0
                    }

                    opacity: win.lumitronBusy ? 0.55 : 1.0

                    MouseArea {
                        id: lumitronArea
                        anchors.fill: parent
                        hoverEnabled: true
                        acceptedButtons: Qt.LeftButton | Qt.RightButton
                        cursorShape: Qt.PointingHandCursor
                        onClicked: function(mouse) {
                            if (mouse.button === Qt.RightButton) win.lumitronToggleScreen();
                            else win.openLumitronManager();
                        }
                    }

                    HudTip { target: lumitronBtn; below: win.cornerTop; shown: lumitronArea.containsMouse; text: win.lumitronTooltip() }
                }

                Rectangle {
                    id: btBtn
                    visible: win.btAvailable
                    width: 24
                    height: 24
                    radius: 7
                    color: win.btEnabled
                        ? (btArea.containsMouse ? "#4738BDF8" : "#3338BDF8")
                        : (btArea.containsMouse ? "#22FFFFFF" : "transparent")
                    border.color: win.btEnabled
                        ? "#8038BDF8"
                        : (btArea.containsMouse ? "#28FFFFFF" : "transparent")
                    border.width: 1

                    Canvas {
                        id: btIcon
                        anchors.centerIn: parent
                        width: 12
                        height: 14
                        property string strokeColor: win.btEnabled
                            ? "#7DD3FC"
                            : (btArea.containsMouse ? "#9CA3AF" : "#6B7280")
                        onStrokeColorChanged: requestPaint()
                        onPaint: {
                            var ctx = getContext("2d");
                            ctx.clearRect(0, 0, width, height);
                            ctx.strokeStyle = strokeColor;
                            ctx.lineWidth = 1.45;
                            ctx.lineCap = "round";
                            ctx.lineJoin = "round";
                            ctx.beginPath();
                            ctx.moveTo(2.6, 4.3);
                            ctx.lineTo(9.4, 9.7);
                            ctx.lineTo(6.0, 12.4);
                            ctx.lineTo(6.0, 1.6);
                            ctx.lineTo(9.4, 4.3);
                            ctx.lineTo(2.6, 9.7);
                            ctx.stroke();
                        }
                    }

                    MouseArea {
                        id: btArea
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: win.toggleBluetooth()
                    }

                    HudTip {
                        target: btBtn; below: win.cornerTop; shown: btArea.containsMouse
                        text: !win.btEnabled ? "Bluetooth off"
                            : win.btConnectedCount > 0 ? "Bluetooth on · " + win.btConnectedCount + " connected" : "Bluetooth on"
                    }
                }

                Rectangle {
                    id: gearBtn
                    width: 24
                    height: 24
                    radius: 7
                    color: win.expanded ? "#3338BDF8" : (gearArea.containsMouse ? "#22FFFFFF" : "transparent")
                    border.color: win.expanded ? "#6638BDF8" : "transparent"
                    border.width: 1

                    Text {
                        anchors.centerIn: parent
                        text: win.expanded ? "✕" : "⚙"
                        color: win.expanded ? "#7DD3FC" : "#9CA3AF"
                        font.pixelSize: win.expanded ? 11 : 13
                    }

                    MouseArea {
                        id: gearArea
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: win.setExpanded(!win.expanded)
                    }
                }
            }

            // --- Compact Quick Audio Output Switcher ---
            ColumnLayout {
                visible: !win.expanded && quickSinksModel.count > 0
                Layout.fillWidth: true
                spacing: 6

                Rectangle {
                    Layout.fillWidth: true
                    height: 1
                    color: "#16FFFFFF"
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6

                    Rectangle {
                        id: audioMuteBtn
                        width: 22
                        height: 22
                        radius: 6
                        Layout.alignment: Qt.AlignTop
                        color: win.defaultSinkMuted
                            ? "#33F87171"
                            : (audioMuteArea.containsMouse ? "#22FFFFFF" : "#12FFFFFF")
                        border.color: win.defaultSinkMuted ? "#80F87171" : "#1AFFFFFF"
                        border.width: 1

                        Text {
                            anchors.centerIn: parent
                            text: win.defaultSinkMuted ? "🔇" : "🔊"
                            font.pixelSize: 11
                        }

                        MouseArea {
                            id: audioMuteArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: win.toggleAudioMute()
                        }

                        HudTip { target: audioMuteBtn; below: win.cornerTop; shown: audioMuteArea.containsMouse; text: win.defaultSinkMuted ? "Unmute" : "Mute" }
                    }

                    Flow {
                        id: quickAudioFlow
                        Layout.fillWidth: true
                        spacing: 5

                        Repeater {
                            model: quickSinksModel
                            delegate: Rectangle {
                                required property string sinkName
                                required property string label
                                required property bool active

                                height: 22
                                width: Math.min(136, Math.max(44, pillContent.implicitWidth + 14))
                                radius: 6
                                color: active
                                    ? "#3338BDF8"
                                    : (pillArea.containsMouse ? "#22FFFFFF" : "#12FFFFFF")
                                border.color: active ? "#8038BDF8" : "#1AFFFFFF"
                                border.width: 1

                                Row {
                                    id: pillContent
                                    anchors.centerIn: parent
                                    spacing: 5

                                    Rectangle {
                                        visible: active
                                        width: 5
                                        height: 5
                                        radius: 2.5
                                        color: win.defaultSinkMuted ? "#F87171" : "#34D399"
                                        anchors.verticalCenter: parent.verticalCenter
                                    }

                                    Text {
                                        text: label
                                        color: active ? "#E0F2FE" : "#D1D5DB"
                                        font.pixelSize: 10
                                        font.weight: active ? Font.DemiBold : Font.Medium
                                        elide: Text.ElideRight
                                        width: Math.min(implicitWidth, 112)
                                        anchors.verticalCenter: parent.verticalCenter
                                    }
                                }

                                MouseArea {
                                    id: pillArea
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: win.selectAudioSink(sinkName)
                                }
                            }
                        }
                    }
                }
            }

            // --- Expanded Minimalist Config + LG C6 Status Drawer ---
            ColumnLayout {
                visible: win.expanded
                Layout.fillWidth: true
                spacing: 10

                Rectangle {
                    Layout.fillWidth: true
                    height: 1
                    color: "#1AFFFFFF"
                }

                // --- LG C6 & Display Status Card ---
                Rectangle {
                    visible: win.hasTvBackend
                    Layout.fillWidth: true
                    implicitHeight: statusCol.implicitHeight + 14
                    radius: 9
                    color: "#12FFFFFF"
                    border.color: "#1AFFFFFF"
                    border.width: 1

                    ColumnLayout {
                        id: statusCol
                        anchors.fill: parent
                        anchors.margins: 8
                        spacing: 4

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6

                            Rectangle {
                                width: 7
                                height: 7
                                radius: 3.5
                                color: win.tvConnected ? "#34D399" : "#F59E0B"
                            }

                            Text {
                                text: "LG C6 OLED"
                                color: "#F3F4F6"
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                                Layout.fillWidth: true
                            }

                            Text {
                                text: win.tvConnected ? "Connected" : "Offline"
                                color: win.tvConnected ? "#6EE7B7" : "#FCD34D"
                                font.pixelSize: 10
                                font.weight: Font.Medium
                            }

                            Rectangle {
                                width: 20
                                height: 20
                                radius: 5
                                color: win.displayConfigOpen ? "#3338BDF8" : (tvCfgArea.containsMouse ? "#22FFFFFF" : "transparent")
                                border.color: win.displayConfigOpen ? "#8038BDF8" : "transparent"
                                border.width: 1

                                Text {
                                    anchors.centerIn: parent
                                    text: "⚙"
                                    color: win.displayConfigOpen ? "#7DD3FC" : (tvCfgArea.containsMouse ? "#E5E7EB" : "#9CA3AF")
                                    font.pixelSize: 11
                                }

                                MouseArea {
                                    id: tvCfgArea
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: win.toggleDisplayConfig()
                                }

                                HudTip { target: tvCfgArea.parent; below: win.cornerTop; shown: tvCfgArea.containsMouse; text: "Monitor / TV settings" }
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6

                            Text {
                                text: (win.tvIp ? win.tvIp + " · " : "") + win.formatAppId(win.currentAppId)
                                color: "#9CA3AF"
                                font.pixelSize: 10
                                Layout.fillWidth: true
                            }
                        }

                        Text {
                            visible: win.displaySummary.length > 0
                            text: win.displaySummary
                            color: "#D1D5DB"
                            font.pixelSize: 10
                            Layout.fillWidth: true
                        }
                    }
                }

                // --- Unobtrusive Display Row (non-TV setups: standard monitor or DDC/CI) ---
                RowLayout {
                    visible: !win.hasTvBackend
                    Layout.fillWidth: true
                    spacing: 6

                    Text {
                        text: win.displaySummary.length > 0
                            ? win.displaySummary
                            : (win.displayBackend === "ddcci" ? "DDC/CI monitor" : "Display")
                        color: "#9CA3AF"
                        font.pixelSize: 10
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }

                    Rectangle {
                        width: 20
                        height: 20
                        radius: 5
                        color: win.displayConfigOpen ? "#3338BDF8" : (monCfgArea.containsMouse ? "#22FFFFFF" : "transparent")
                        border.color: win.displayConfigOpen ? "#8038BDF8" : "transparent"
                        border.width: 1

                        Text {
                            anchors.centerIn: parent
                            text: "⚙"
                            color: win.displayConfigOpen ? "#7DD3FC" : (monCfgArea.containsMouse ? "#E5E7EB" : "#6B7280")
                            font.pixelSize: 11
                        }

                        MouseArea {
                            id: monCfgArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: win.toggleDisplayConfig()
                        }

                        HudTip { target: monCfgArea.parent; below: win.cornerTop; shown: monCfgArea.containsMouse; text: "Monitor / TV settings" }
                    }
                }

                // --- Inline Monitor / TV Configuration Panel ---
                Rectangle {
                    visible: win.displayConfigOpen
                    Layout.fillWidth: true
                    implicitHeight: dispCfgCol.implicitHeight + 16
                    radius: 9
                    color: "#1C000000"
                    border.color: "#26FFFFFF"
                    border.width: 1

                    ColumnLayout {
                        id: dispCfgCol
                        anchors.fill: parent
                        anchors.margins: 8
                        spacing: 7

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6
                            Text {
                                text: "Monitor / TV"
                                color: "#F3F4F6"
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                                Layout.fillWidth: true
                            }
                            Text {
                                text: "✕"
                                color: dispCloseMa.containsMouse ? "#F3F4F6" : "#6B7280"
                                font.pixelSize: 11
                                MouseArea {
                                    id: dispCloseMa
                                    anchors.fill: parent
                                    anchors.margins: -4
                                    hoverEnabled: true
                                    enabled: !win.dispPairing
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: win.displayConfigOpen = false
                                }
                            }
                        }

                        // Backend picker
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 4
                            Repeater {
                                model: [
                                    { label: "Auto", val: "auto" },
                                    { label: "LG webOS", val: "lg_webos" },
                                    { label: "DDC/CI", val: "ddcci" },
                                    { label: "None", val: "none" }
                                ]
                                delegate: Rectangle {
                                    required property var modelData
                                    Layout.fillWidth: true
                                    height: 21
                                    radius: 5
                                    color: win.dispBackend === modelData.val ? "#3338BDF8" : (bkMa.containsMouse ? "#1FFFFFFF" : "#10FFFFFF")
                                    border.color: win.dispBackend === modelData.val ? "#8038BDF8" : "#1AFFFFFF"
                                    border.width: 1
                                    Text {
                                        anchors.centerIn: parent
                                        text: modelData.label
                                        color: win.dispBackend === modelData.val ? "#7DD3FC" : "#D1D5DB"
                                        font.pixelSize: 10
                                        font.weight: Font.Medium
                                    }
                                    MouseArea {
                                        id: bkMa
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        enabled: !win.dispLoading && !win.dispSaving && !win.dispPairing
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: { win.dispBackend = modelData.val; win.dispInfo = ""; }
                                    }
                                }
                            }
                        }

                        // LG webOS TV fields
                        ColumnLayout {
                            visible: win.dispBackend === "lg_webos" || win.dispBackend === "auto"
                            Layout.fillWidth: true
                            spacing: 5

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Text {
                                    text: win.dispTvIp.trim() === "" ? "No TV IP set" : (win.dispTvPaired ? "TV paired" : "TV not paired")
                                    color: win.dispTvPaired ? "#6EE7B7" : "#9CA3AF"
                                    font.pixelSize: 10
                                    Layout.fillWidth: true
                                }
                                Rectangle {
                                    height: 21
                                    width: pairLbl.implicitWidth + 14
                                    radius: 5
                                    opacity: (!win.dispLoading && !win.dispSaving && !win.dispPairing && win.dispTvIp.trim() !== "") ? 1.0 : 0.45
                                    color: (!win.dispTvPaired && win.dispTvIp.trim() !== "") ? "#3338BDF8" : (pairMa.containsMouse ? "#22FFFFFF" : "#12FFFFFF")
                                    border.color: (!win.dispTvPaired && win.dispTvIp.trim() !== "") ? "#8038BDF8" : "#26FFFFFF"
                                    border.width: 1
                                    Text {
                                        id: pairLbl
                                        anchors.centerIn: parent
                                        text: win.dispPairing ? "Pairing…" : (win.dispTvPaired ? "Re-pair TV" : "Pair TV")
                                        color: (!win.dispTvPaired && win.dispTvIp.trim() !== "") ? "#7DD3FC" : "#E5E7EB"
                                        font.pixelSize: 10
                                        font.weight: Font.Medium
                                    }
                                    MouseArea {
                                        id: pairMa
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        enabled: !win.dispLoading && !win.dispSaving && !win.dispPairing && win.dispTvIp.trim() !== ""
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: win.pairDisplayTv()
                                    }
                                }
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Text { text: "TV IP"; color: "#9CA3AF"; font.pixelSize: 10; Layout.preferredWidth: 46 }
                                TextField {
                                    Layout.fillWidth: true; implicitHeight: 22
                                    text: win.dispTvIp; placeholderText: "192.168.1.50"; placeholderTextColor: "#6B7280"
                                    color: "#F3F4F6"; font { pixelSize: 10; family: "monospace" }
                                    leftPadding: 6; rightPadding: 6; topPadding: 2; bottomPadding: 2
                                    background: Rectangle { radius: 5; color: parent.activeFocus ? "#30000000" : "#14FFFFFF"; border.color: parent.activeFocus ? "#8038BDF8" : "#24FFFFFF" }
                                    onTextEdited: { win.dispTvIp = text; win.dispInfo = ""; }
                                    onActiveFocusChanged: if (activeFocus) win.requestActivate()
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Text { text: "MAC"; color: "#9CA3AF"; font.pixelSize: 10; Layout.preferredWidth: 46 }
                                TextField {
                                    Layout.fillWidth: true; implicitHeight: 22
                                    text: win.dispTvMac; placeholderText: "AA:BB:CC:DD:EE:FF"; placeholderTextColor: "#6B7280"
                                    color: "#F3F4F6"; font { pixelSize: 10; family: "monospace" }
                                    leftPadding: 6; rightPadding: 6; topPadding: 2; bottomPadding: 2
                                    background: Rectangle { radius: 5; color: parent.activeFocus ? "#30000000" : "#14FFFFFF"; border.color: parent.activeFocus ? "#8038BDF8" : "#24FFFFFF" }
                                    onTextEdited: { win.dispTvMac = text; win.dispInfo = ""; }
                                    onActiveFocusChanged: if (activeFocus) win.requestActivate()
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Text { text: "Input"; color: "#9CA3AF"; font.pixelSize: 10; Layout.preferredWidth: 46 }
                                TextField {
                                    Layout.fillWidth: true; implicitHeight: 22
                                    text: win.dispTvInput; placeholderText: "HDMI_1 (auto on pair)"; placeholderTextColor: "#6B7280"
                                    color: "#F3F4F6"; font { pixelSize: 10; family: "monospace" }
                                    leftPadding: 6; rightPadding: 6; topPadding: 2; bottomPadding: 2
                                    background: Rectangle { radius: 5; color: parent.activeFocus ? "#30000000" : "#14FFFFFF"; border.color: parent.activeFocus ? "#8038BDF8" : "#24FFFFFF" }
                                    onTextEdited: { win.dispTvInput = text; win.dispInfo = ""; }
                                    onActiveFocusChanged: if (activeFocus) win.requestActivate()
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Text { text: "WoL"; color: "#9CA3AF"; font.pixelSize: 10; Layout.preferredWidth: 46 }
                                TextField {
                                    Layout.fillWidth: true; implicitHeight: 22
                                    text: win.dispTvWol; placeholderText: "255.255.255.255"; placeholderTextColor: "#6B7280"
                                    color: "#F3F4F6"; font { pixelSize: 10; family: "monospace" }
                                    leftPadding: 6; rightPadding: 6; topPadding: 2; bottomPadding: 2
                                    background: Rectangle { radius: 5; color: parent.activeFocus ? "#30000000" : "#14FFFFFF"; border.color: parent.activeFocus ? "#8038BDF8" : "#24FFFFFF" }
                                    onTextEdited: { win.dispTvWol = text; win.dispInfo = ""; }
                                    onActiveFocusChanged: if (activeFocus) win.requestActivate()
                                }
                            }

                            // Compact TV option checkboxes
                            GridLayout {
                                visible: win.dispBackend === "lg_webos" || win.dispTvIp.trim() !== ""
                                Layout.fillWidth: true
                                Layout.topMargin: 2
                                columns: 2
                                columnSpacing: 8
                                rowSpacing: 4
                                Repeater {
                                    model: [
                                        { label: "Use SSL (3001)", key: "dispTvSsl" },
                                        { label: "Wake on boot", key: "dispWakeBoot" },
                                        { label: "Switch input", key: "dispSwitchInput" },
                                        { label: "PC input only", key: "dispInputAware" },
                                        { label: "Blank on lock", key: "dispBlankLock" },
                                        { label: "Off on sleep", key: "dispOffSuspend" },
                                        { label: "Off on shutdown", key: "dispOffShutdown" },
                                        { label: "Wake on mouse", key: "dispWakePointer" }
                                    ]
                                    delegate: RowLayout {
                                        required property var modelData
                                        readonly property bool on: !!win[modelData.key]
                                        Layout.fillWidth: true
                                        spacing: 5
                                        Rectangle {
                                            width: 14; height: 14; radius: 3
                                            color: on ? "#3338BDF8" : "#10FFFFFF"
                                            border.color: on ? "#8038BDF8" : "#30FFFFFF"
                                            border.width: 1
                                            Text { anchors.centerIn: parent; visible: on; text: "✓"; color: "#7DD3FC"; font.pixelSize: 9; font.bold: true }
                                            MouseArea {
                                                anchors.fill: parent
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: { win[modelData.key] = !on; win.dispInfo = ""; }
                                            }
                                        }
                                        Text {
                                            text: modelData.label
                                            color: "#D1D5DB"
                                            font.pixelSize: 10
                                            Layout.fillWidth: true
                                            MouseArea {
                                                anchors.fill: parent
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: { win[modelData.key] = !on; win.dispInfo = ""; }
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // DDC/CI monitor fields
                        ColumnLayout {
                            visible: win.dispBackend === "ddcci"
                            Layout.fillWidth: true
                            spacing: 5

                            Flow {
                                visible: win.dispDdcMonitors.length > 0
                                Layout.fillWidth: true
                                spacing: 4
                                Repeater {
                                    model: win.dispDdcMonitors
                                    delegate: Rectangle {
                                        required property var modelData
                                        height: 20
                                        width: dmLbl.implicitWidth + 10
                                        radius: 5
                                        color: win.dispDdcMonitor === modelData.selector ? "#3338BDF8" : "#12FFFFFF"
                                        border.color: win.dispDdcMonitor === modelData.selector ? "#8038BDF8" : "#24FFFFFF"
                                        border.width: 1
                                        Text {
                                            id: dmLbl
                                            anchors.centerIn: parent
                                            text: modelData.label
                                            color: win.dispDdcMonitor === modelData.selector ? "#7DD3FC" : "#D1D5DB"
                                            font.pixelSize: 10
                                        }
                                        MouseArea {
                                            anchors.fill: parent
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: { win.dispDdcMonitor = modelData.selector; win.dispInfo = ""; }
                                        }
                                    }
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Text { text: "Monitor"; color: "#9CA3AF"; font.pixelSize: 10; Layout.preferredWidth: 46 }
                                TextField {
                                    Layout.fillWidth: true; implicitHeight: 22
                                    text: win.dispDdcMonitor; placeholderText: "Blank = auto"; placeholderTextColor: "#6B7280"
                                    color: "#F3F4F6"; font { pixelSize: 10; family: "monospace" }
                                    leftPadding: 6; rightPadding: 6; topPadding: 2; bottomPadding: 2
                                    background: Rectangle { radius: 5; color: parent.activeFocus ? "#30000000" : "#14FFFFFF"; border.color: parent.activeFocus ? "#8038BDF8" : "#24FFFFFF" }
                                    onTextEdited: { win.dispDdcMonitor = text; win.dispInfo = ""; }
                                    onActiveFocusChanged: if (activeFocus) win.requestActivate()
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Text { text: "Profile"; color: "#9CA3AF"; font.pixelSize: 10; Layout.preferredWidth: 46 }
                                TextField {
                                    Layout.fillWidth: true; implicitHeight: 22
                                    text: win.dispDdcProfile; placeholderText: "Blank = match EDID"; placeholderTextColor: "#6B7280"
                                    color: "#F3F4F6"; font { pixelSize: 10; family: "monospace" }
                                    leftPadding: 6; rightPadding: 6; topPadding: 2; bottomPadding: 2
                                    background: Rectangle { radius: 5; color: parent.activeFocus ? "#30000000" : "#14FFFFFF"; border.color: parent.activeFocus ? "#8038BDF8" : "#24FFFFFF" }
                                    onTextEdited: { win.dispDdcProfile = text; win.dispInfo = ""; }
                                    onActiveFocusChanged: if (activeFocus) win.requestActivate()
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 4
                                Text { text: "DDC"; color: "#9CA3AF"; font.pixelSize: 10; Layout.preferredWidth: 46 }
                                Repeater {
                                    model: [
                                        { label: "Auto", val: "auto" },
                                        { label: "On", val: "on" },
                                        { label: "Off", val: "off" }
                                    ]
                                    delegate: Rectangle {
                                        required property var modelData
                                        Layout.fillWidth: true; height: 20; radius: 5
                                        color: win.dispDdcBrightness === modelData.val ? "#3338BDF8" : "#10FFFFFF"
                                        border.color: win.dispDdcBrightness === modelData.val ? "#8038BDF8" : "#1AFFFFFF"
                                        border.width: 1
                                        Text {
                                            anchors.centerIn: parent
                                            text: modelData.label
                                            color: win.dispDdcBrightness === modelData.val ? "#7DD3FC" : "#D1D5DB"
                                            font.pixelSize: 10
                                        }
                                        MouseArea {
                                            anchors.fill: parent
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: { win.dispDdcBrightness = modelData.val; win.dispInfo = ""; }
                                        }
                                    }
                                }
                            }
                        }

                        Text {
                            visible: win.dispError !== ""
                            Layout.fillWidth: true; wrapMode: Text.WordWrap
                            text: win.dispError; color: "#FCA5A5"; font.pixelSize: 10
                        }
                        Text {
                            visible: win.dispInfo !== ""
                            Layout.fillWidth: true; wrapMode: Text.WordWrap
                            text: win.dispInfo; color: "#7DD3FC"; font.pixelSize: 10
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6
                            Item { Layout.fillWidth: true }
                            Rectangle {
                                height: 22; width: 54; radius: 5
                                color: dispCancelMa.containsMouse ? "#20FFFFFF" : "transparent"
                                Text { anchors.centerIn: parent; text: "Close"; color: "#9CA3AF"; font.pixelSize: 10 }
                                MouseArea {
                                    id: dispCancelMa
                                    anchors.fill: parent; hoverEnabled: true
                                    enabled: !win.dispPairing
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: win.displayConfigOpen = false
                                }
                            }
                            Rectangle {
                                height: 22; width: 58; radius: 5
                                opacity: (!win.dispLoading && !win.dispSaving && !win.dispPairing) ? 1.0 : 0.45
                                color: dispSaveMa.containsMouse ? "#4D38BDF8" : "#3338BDF8"
                                border.color: "#8038BDF8"; border.width: 1
                                Text { anchors.centerIn: parent; text: win.dispSaving ? "Saving…" : "Save"; color: "#7DD3FC"; font.pixelSize: 10; font.weight: Font.Medium }
                                MouseArea {
                                    id: dispSaveMa
                                    anchors.fill: parent; hoverEnabled: true
                                    enabled: !win.dispLoading && !win.dispSaving && !win.dispPairing
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: win.saveDisplayConfig()
                                }
                            }
                        }
                    }
                }

                // --- Dimming Slider ---
                Item {
                    Layout.fillWidth: true
                    implicitHeight: dimCol.implicitHeight

                    HoverHandler {
                        id: dimAreaHover
                        onHoveredChanged: {
                            if (!hovered && !dimSlider.first.pressed && !dimSlider.second.pressed) {
                                win.httpGet("/preview-dim?active=0", null);
                            }
                        }
                    }

                    ColumnLayout {
                        id: dimCol
                        anchors.fill: parent
                        spacing: 4

                        RowLayout {
                            Layout.fillWidth: true
                            Text {
                                text: "Brightness"
                                color: "#9CA3AF"
                                font.pixelSize: 11
                                Layout.fillWidth: true
                            }
                            Text {
                                text: "Dimmed " + win.dimPercent + "%"
                                color: dimSlider.first.pressed ? "#7DD3FC" : "#D1D5DB"
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                            }
                            Text {
                                text: "·"
                                color: "#6B7280"
                                font.pixelSize: 11
                            }
                            Text {
                                text: "Normal " + (win.normalBrightness >= 0 ? win.normalBrightness + "%" : "—")
                                color: dimSlider.second.pressed ? "#7DD3FC" : "#F3F4F6"
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                            }
                        }

                        // Left handle: brightness while parked. Right handle: KDE's normal
                        // brightness (the Plasma brightness setting).
                        RangeSlider {
                            id: dimSlider
                            Layout.fillWidth: true
                            from: 0
                            to: 100
                            stepSize: 1
                            snapMode: RangeSlider.SnapAlways
                            enabled: win.normalBrightness >= 0

                            function sync() {
                                if (first.pressed || second.pressed) return;
                                var hi = win.normalBrightness >= 0 ? win.normalBrightness : 100;
                                setValues(Math.min(win.dimPercent, hi), hi);
                            }
                            Component.onCompleted: sync()
                            Connections {
                                target: win
                                function onDimPercentChanged() { dimSlider.sync(); }
                                function onNormalBrightnessChanged() { dimSlider.sync(); }
                            }

                            first.onMoved: {
                                win.dimPercent = Math.round(first.value);
                                dimDebounce.restart();
                            }
                            second.onMoved: {
                                win.normalBrightness = Math.round(second.value);
                                // Normal dragged below the dimmed level pushes it down too.
                                if (win.dimPercent > win.normalBrightness) {
                                    win.dimPercent = win.normalBrightness;
                                    dimDebounce.restart();
                                }
                                normalDebounce.restart();
                            }
                            first.onPressedChanged: {
                                if (!first.pressed && !dimAreaHover.hovered) {
                                    win.httpGet("/preview-dim?active=0", null);
                                }
                            }
                            second.onPressedChanged: {
                                if (!second.pressed && !dimAreaHover.hovered) {
                                    win.httpGet("/preview-dim?active=0", null);
                                }
                            }

                            background: Rectangle {
                                x: dimSlider.leftPadding
                                y: dimSlider.topPadding + dimSlider.availableHeight / 2 - height / 2
                                implicitWidth: 200
                                implicitHeight: 4
                                width: dimSlider.availableWidth
                                height: implicitHeight
                                radius: 2
                                color: "#26FFFFFF"

                                // Span between the dimmed and normal levels.
                                Rectangle {
                                    x: dimSlider.first.visualPosition * parent.width
                                    width: (dimSlider.second.visualPosition - dimSlider.first.visualPosition) * parent.width
                                    height: parent.height
                                    color: "#38BDF8"
                                    radius: 2
                                }
                            }

                            // Dimmed: hollow dark handle.
                            first.handle: Rectangle {
                                x: dimSlider.leftPadding + dimSlider.first.visualPosition * (dimSlider.availableWidth - width)
                                y: dimSlider.topPadding + dimSlider.availableHeight / 2 - height / 2
                                implicitWidth: 14
                                implicitHeight: 14
                                radius: 7
                                color: dimSlider.first.pressed ? "#0C4A6E" : "#111318"
                                border.color: "#38BDF8"
                                border.width: 2
                            }

                            // Normal: bright filled handle.
                            second.handle: Rectangle {
                                x: dimSlider.leftPadding + dimSlider.second.visualPosition * (dimSlider.availableWidth - width)
                                y: dimSlider.topPadding + dimSlider.availableHeight / 2 - height / 2
                                implicitWidth: 14
                                implicitHeight: 14
                                radius: 7
                                color: dimSlider.second.pressed ? "#BAE6FD" : "#F8FAFC"
                                border.color: "#38BDF8"
                                border.width: 2
                            }
                        }
                    }
                }

                // --- TV Volume & Mute ---
                RowLayout {
                    visible: win.hasTvBackend && win.hasDisplayCap("volume")
                    Layout.fillWidth: true
                    spacing: 8
                    opacity: win.tvConnected ? 1.0 : 0.45

                    Rectangle {
                        width: 24
                        height: 24
                        radius: 6
                        color: win.tvMuted ? "#33F87171" : (muteArea.containsMouse ? "#22FFFFFF" : "#12FFFFFF")
                        border.color: win.tvMuted ? "#80F87171" : "#18FFFFFF"
                        border.width: 1

                        Text {
                            anchors.centerIn: parent
                            text: win.tvMuted ? "🔇" : "🔊"
                            font.pixelSize: 11
                        }

                        MouseArea {
                            id: muteArea
                            anchors.fill: parent
                            hoverEnabled: true
                            enabled: win.tvConnected
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                win.tvMuted = !win.tvMuted;
                                win.httpGet("/tv/mute?muted=" + (win.tvMuted ? "1" : "0"), null);
                            }
                        }
                    }

                    Slider {
                        id: volSlider
                        Layout.fillWidth: true
                        from: 0
                        to: 100
                        stepSize: 1
                        value: win.tvVolume
                        enabled: win.tvConnected
                        onMoved: {
                            win.tvVolume = Math.round(value);
                            volDebounce.restart();
                        }

                        background: Rectangle {
                            x: volSlider.leftPadding
                            y: volSlider.topPadding + volSlider.availableHeight / 2 - height / 2
                            implicitWidth: 130
                            implicitHeight: 4
                            width: volSlider.availableWidth
                            height: implicitHeight
                            radius: 2
                            color: "#26FFFFFF"

                            Rectangle {
                                width: volSlider.visualPosition * parent.width
                                height: parent.height
                                color: "#F59E0B"
                                radius: 2
                            }
                        }

                        handle: Rectangle {
                            x: volSlider.leftPadding + volSlider.visualPosition * (volSlider.availableWidth - width)
                            y: volSlider.topPadding + volSlider.availableHeight / 2 - height / 2
                            implicitWidth: 13
                            implicitHeight: 13
                            radius: 6.5
                            color: volSlider.pressed ? "#FDE68A" : "#F8FAFC"
                            border.color: "#F59E0B"
                            border.width: 2
                        }
                    }

                    Text {
                        text: win.hasVolume ? ("Vol " + win.tvVolume) : "Vol —"
                        color: "#FCD34D"
                        font.pixelSize: 11
                        font.weight: Font.Medium
                        Layout.preferredWidth: 42
                        horizontalAlignment: Text.AlignRight
                    }
                }

                // --- Idle OLED Screen-Off Selector ---
                RowLayout {
                    visible: win.hasTvBackend && win.hasDisplayCap("panel_blank")
                    Layout.fillWidth: true
                    spacing: 6

                    Text {
                        text: "Idle Off"
                        color: "#9CA3AF"
                        font.pixelSize: 11
                        Layout.preferredWidth: 44
                    }

                    Repeater {
                        model: [
                            { label: "Off", secs: 0 },
                            { label: "3m", secs: 180 },
                            { label: "5m", secs: 300 },
                            { label: "10m", secs: 600 },
                            { label: "15m", secs: 900 }
                        ]
                        delegate: Rectangle {
                            required property var modelData
                            Layout.fillWidth: true
                            height: 22
                            radius: 6
                            color: win.idleSeconds === modelData.secs ? "#3338BDF8" : (idleArea.containsMouse ? "#1FFFFFFF" : "#12FFFFFF")
                            border.color: win.idleSeconds === modelData.secs ? "#8038BDF8" : "#18FFFFFF"
                            border.width: 1

                            Text {
                                anchors.centerIn: parent
                                text: modelData.label
                                color: win.idleSeconds === modelData.secs ? "#7DD3FC" : "#D1D5DB"
                                font.pixelSize: 10
                                font.weight: Font.Medium
                            }

                            MouseArea {
                                id: idleArea
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: {
                                    win.idleSeconds = modelData.secs;
                                    win.applyConfig({ "idle_screen_off_s": modelData.secs });
                                }
                            }
                        }
                    }
                }

                // --- Corner: keep the PC awake (no sleep, display off or screen saver) while parked ---
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6

                    Text {
                        text: "Keep awake while parked"
                        color: "#9CA3AF"
                        font.pixelSize: 11
                        Layout.fillWidth: true
                    }

                    Rectangle {
                        width: 34
                        height: 18
                        radius: 9
                        color: win.keepAwake ? "#3338BDF8" : "#12FFFFFF"
                        border.color: win.keepAwake ? "#8038BDF8" : "#28FFFFFF"
                        border.width: 1

                        Rectangle {
                            width: 12
                            height: 12
                            radius: 6
                            y: 3
                            x: win.keepAwake ? parent.width - width - 3 : 3
                            color: win.keepAwake ? "#7DD3FC" : "#6B7280"
                            Behavior on x { NumberAnimation { duration: 120 } }
                        }

                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                win.keepAwake = !win.keepAwake;
                                win.applyConfig({ "keep_awake": win.keepAwake ? 1 : 0 });
                            }
                        }
                    }
                }

                // --- Lumitron Screen Mirror: hide this HUD while selecting ---
                RowLayout {
                    visible: win.screenAvailable
                    Layout.fillWidth: true
                    spacing: 6

                    Text {
                        text: "Screen select hides HUD"
                        color: "#9CA3AF"
                        font.pixelSize: 11
                        Layout.fillWidth: true
                    }

                    Rectangle {
                        width: 34
                        height: 18
                        radius: 9
                        color: win.screenDismissHud ? "#3338BDF8" : "#12FFFFFF"
                        border.color: win.screenDismissHud ? "#8038BDF8" : "#28FFFFFF"
                        border.width: 1

                        Rectangle {
                            width: 12
                            height: 12
                            radius: 6
                            y: 3
                            x: win.screenDismissHud ? parent.width - width - 3 : 3
                            color: win.screenDismissHud ? "#7DD3FC" : "#6B7280"
                            Behavior on x { NumberAnimation { duration: 120 } }
                        }

                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                win.screenDismissHud = !win.screenDismissHud;
                                win.applyConfig({ "screen_dismiss_hud": win.screenDismissHud ? 1 : 0 });
                            }
                        }
                    }
                }

                // --- Hot Corner Position Selector ---
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 4

                    Text {
                        text: "Hot corner"
                        color: "#9CA3AF"
                        font.pixelSize: 11
                        Layout.preferredWidth: 62
                    }

                    Repeater {
                        model: [
                            { label: "Top-L", val: "top-left", tip: "Top-left corner" },
                            { label: "Top-R", val: "top-right", tip: "Top-right corner" },
                            { label: "Bot-L", val: "bottom-left", tip: "Bottom-left corner" },
                            { label: "Bot-R", val: "bottom-right", tip: "Bottom-right corner" },
                            { label: "Off", val: "none", tip: "Disable hot corner (re-enable from the tray icon)" }
                        ]
                        delegate: Rectangle {
                            required property var modelData
                            Layout.fillWidth: true
                            height: 22
                            radius: 6
                            color: win.cornerChoice === modelData.val ? "#3338BDF8" : (cPosArea.containsMouse ? "#1FFFFFFF" : "#12FFFFFF")
                            border.color: win.cornerChoice === modelData.val ? "#8038BDF8" : "#18FFFFFF"
                            border.width: 1

                            Text {
                                anchors.centerIn: parent
                                text: modelData.label
                                color: win.cornerChoice === modelData.val ? "#7DD3FC" : "#D1D5DB"
                                font.pixelSize: 10
                                font.weight: Font.Medium
                            }

                            MouseArea {
                                id: cPosArea
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: win.setCornerPosition(modelData.val)
                            }

                            HudTip { target: cPosArea.parent; below: win.cornerTop; shown: cPosArea.containsMouse; text: modelData.tip }
                        }
                    }
                }

                // --- PC Audio Outputs (Quick-Switch Selection & Short Names) ---
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: audioSettingsCol.implicitHeight + 16
                    radius: 9
                    color: "#12FFFFFF"
                    border.color: "#1AFFFFFF"
                    border.width: 1

                    ColumnLayout {
                        id: audioSettingsCol
                        anchors.top: parent.top
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.margins: 8
                        spacing: 6

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6

                            Text {
                                text: "Audio Outputs"
                                color: "#F3F4F6"
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                                Layout.fillWidth: true
                            }

                            Text {
                                text: "Pin · Short name"
                                color: "#6B7280"
                                font.pixelSize: 9
                            }
                        }

                        Text {
                            visible: audioSinksModel.count === 0
                            text: "No audio outputs detected"
                            color: "#6B7280"
                            font.pixelSize: 10
                            Layout.fillWidth: true
                        }

                        Flickable {
                            visible: audioSinksModel.count > 0
                            Layout.fillWidth: true
                            Layout.preferredHeight: Math.min(audioListCol.implicitHeight, 136)
                            contentWidth: width
                            contentHeight: audioListCol.implicitHeight
                            clip: true
                            boundsBehavior: Flickable.StopAtBounds
                            interactive: contentHeight > height

                            ColumnLayout {
                                id: audioListCol
                                width: parent.width
                                spacing: 5

                                Repeater {
                                    model: audioSinksModel
                                    delegate: RowLayout {
                                        required property string sinkName
                                        required property string description
                                        required property string defaultLabel
                                        required property string customLabel
                                        required property bool selected
                                        required property bool active

                                        Layout.fillWidth: true
                                        spacing: 6

                                        // Pin-to-popup checkbox
                                        Rectangle {
                                            width: 18
                                            height: 18
                                            radius: 5
                                            color: selected
                                                ? "#3338BDF8"
                                                : (pinArea.containsMouse ? "#22FFFFFF" : "#10FFFFFF")
                                            border.color: selected ? "#8038BDF8" : "#30FFFFFF"
                                            border.width: 1

                                            Text {
                                                anchors.centerIn: parent
                                                visible: selected
                                                text: "✓"
                                                color: "#7DD3FC"
                                                font.pixelSize: 11
                                                font.bold: true
                                            }

                                            MouseArea {
                                                id: pinArea
                                                anchors.fill: parent
                                                hoverEnabled: true
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: win.toggleAudioPin(sinkName, !selected)
                                            }
                                        }

                                        // Clickable device name (also switches active output)
                                        Rectangle {
                                            Layout.fillWidth: true
                                            implicitHeight: 22
                                            radius: 5
                                            color: devArea.containsMouse ? "#18FFFFFF" : "transparent"

                                            RowLayout {
                                                anchors.fill: parent
                                                anchors.leftMargin: 4
                                                anchors.rightMargin: 4
                                                spacing: 5

                                                Rectangle {
                                                    width: 6
                                                    height: 6
                                                    radius: 3
                                                    color: active ? "#34D399" : "#4B5563"
                                                }

                                                Text {
                                                    id: devLabel
                                                    text: description
                                                    color: active ? "#6EE7B7" : "#D1D5DB"
                                                    font.pixelSize: 10
                                                    font.weight: active ? Font.Medium : Font.Normal
                                                    elide: Text.ElideRight
                                                    Layout.fillWidth: true
                                                }
                                            }

                                            MouseArea {
                                                id: devArea
                                                anchors.fill: parent
                                                hoverEnabled: true
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: win.selectAudioSink(sinkName)
                                            }

                                            HudTip { target: devArea.parent; below: win.cornerTop; shown: devArea.containsMouse && devLabel.truncated; text: description }
                                        }

                                        // Custom short name input
                                        TextField {
                                            id: nameField
                                            Layout.preferredWidth: 100
                                            implicitHeight: 22
                                            text: customLabel
                                            placeholderText: defaultLabel
                                            placeholderTextColor: "#6B7280"
                                            color: "#F3F4F6"
                                            selectionColor: "#4D38BDF8"
                                            selectedTextColor: "#F8FAFC"
                                            font.pixelSize: 10
                                            leftPadding: 6
                                            rightPadding: 6
                                            topPadding: 2
                                            bottomPadding: 2
                                            selectByMouse: true
                                            maximumLength: 24

                                            background: Rectangle {
                                                radius: 5
                                                color: nameField.activeFocus ? "#30000000" : "#1C000000"
                                                border.color: nameField.activeFocus ? "#8038BDF8" : "#26FFFFFF"
                                                border.width: 1
                                            }

                                            Timer {
                                                id: labelSaveTimer
                                                interval: 450
                                                repeat: false
                                                onTriggered: win.saveAudioLabel(sinkName, nameField.text)
                                            }

                                            onTextEdited: labelSaveTimer.restart()

                                            onAccepted: {
                                                labelSaveTimer.stop();
                                                win.saveAudioLabel(sinkName, text);
                                                nameField.focus = false;
                                            }

                                            onActiveFocusChanged: {
                                                if (activeFocus) {
                                                    win.editingSinkName = sinkName;
                                                    win.requestActivate();
                                                } else {
                                                    if (win.editingSinkName === sinkName) {
                                                        win.editingSinkName = "";
                                                    }
                                                    if (labelSaveTimer.running) {
                                                        labelSaveTimer.stop();
                                                    }
                                                    win.saveAudioLabel(sinkName, text);
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                // --- Footer: TV Standby Button ---
                RowLayout {
                    visible: win.hasTvBackend && win.hasDisplayCap("standby")
                    Layout.fillWidth: true
                    spacing: 8

                    Text {
                        text: "Click corner → TV Standby"
                        color: "#6B7280"
                        font.pixelSize: 10
                        Layout.fillWidth: true
                    }

                    Rectangle {
                        height: 24
                        width: 92
                        radius: 6
                        color: standbyArea.containsMouse ? "#33F87171" : "#18F87171"
                        border.color: "#4DF87171"
                        border.width: 1
                        opacity: win.tvConnected ? 1.0 : 0.45

                        Text {
                            anchors.centerIn: parent
                            text: "⏻ Standby"
                            color: "#FCA5A5"
                            font.pixelSize: 10
                            font.weight: Font.Medium
                        }

                        MouseArea {
                            id: standbyArea
                            anchors.fill: parent
                            hoverEnabled: true
                            enabled: win.tvConnected
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                win.httpGet("/tv/standby", null);
                                win.setExpanded(false);
                            }
                        }
                    }
                }
            }
        }
    }
}
