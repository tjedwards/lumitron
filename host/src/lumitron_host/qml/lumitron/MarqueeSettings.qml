import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Marquee overlay options (mirrors ClockSettings.qml). Two layers: global options
// (selection.overlays.marquee) and the playing scene's own options (scenes.<name>.marquee).
// Edits merge for 220 ms and go out as one partial patch (PUT /lumitron/overlay/marquee).
ColumnLayout {
    id: ms
    readonly property string scene: Store.playingScene
    readonly property var own: Store.sceneMarquee(scene)
    property string layerPick: ""
    readonly property string editLayer: layerPick || (own ? "scene" : "global")
    readonly property string target: editLayer === "scene" ? scene : ""
    readonly property var globalMarquee: Store.overlays.marquee
    readonly property var marquee: target && own ? own : globalMarquee
    readonly property var defaults: ({
        "message": "Hello from Lumitron {heart}",
        "show_time": false,
        "clock_24h": false,
        "weather": true,
        "location": "",
        "units": "auto",
        "news": "off",
        "feed_url": "",
        "style": "ticker",
        "anchor": "bottom",
        "align": "center",
        "offset": [0, 0],
        "wave_amp": 2,
        "diag_angle": 25,
        "drum_mag": 2.4,
        "card_step": 100,
        "card_pan": false,
        "orientation": "upright",
        "font": "auto",
        "theme": "amber",
        "color": [255, 180, 60],
        "blocking": "box",
        "opacity": 75,
        "brightness": 0.18,
        "smooth": true,
        "speed": 1.0,
        "hold": 3.0,
        "behavior": "always",
        "period_s": 300,
        "show_s": 30
    })
    property var local: ({})
    property var pending: ({})
    property string pendingTarget: ""
    property var globalBefore: null
    property var globalChanges: ({})
    readonly property bool reviewing: globalBefore !== null
    onMarqueeChanged: if (!flush.running) local = ({})
    onSceneChanged: layerPick = ""
    onTargetChanged: { send(); local = ({}); picker.close(); }

    function get(key) {
        if (local[key] !== undefined) return local[key] !== null ? local[key] : defaults[key];
        return marquee && marquee[key] !== undefined && marquee[key] !== null ? marquee[key] : defaults[key];
    }
    readonly property string styleName: String(get("style"))
    readonly property string nudgeKey: styleName + ":" + get("orientation") + ":" + get("font") + ":"
                                       + (styleName === "stacked" ? get("align") : get("anchor"))
    readonly property string nudgeLabel: styleName + " · " + get("font") + " · "
                                         + (styleName === "stacked" ? get("align") : get("anchor"))
                                         + (get("orientation") !== "upright" ? " · " + get("orientation") : "")
    function effectiveOffsets() {
        var out = Object.assign({}, (marquee && marquee.offsets) || {});
        if (local.offsets) {
            for (var k in local.offsets) {
                if (local.offsets[k] === null) delete out[k];
                else out[k] = local.offsets[k];
            }
        }
        return out;
    }
    function currentOffset() {
        var offs = effectiveOffsets();
        if (offs[nudgeKey] !== undefined) return offs[nudgeKey];
        if (Object.keys(offs).length > 0) return [0, 0];
        return get("offset");
    }
    readonly property var curOffset: currentOffset()
    function merged(o, changes) {
        var r = Object.assign({}, o, changes);
        if (changes.offsets) r.offsets = Object.assign({}, o.offsets, changes.offsets);
        return r;
    }
    function edit(changes) {
        if (target !== pendingTarget) send();
        pendingTarget = target;
        if (target === "" && scene !== "") {
            if (globalBefore === null) globalBefore = JSON.parse(JSON.stringify(globalMarquee || {}));
            globalChanges = merged(globalChanges, changes);
        }
        local = merged(local, changes);
        pending = merged(pending, changes);
        flush.restart();
    }
    function revertPatch() {
        var b = globalBefore || {}, p = {};
        for (var k in globalChanges) {
            if (k === "offsets") {
                var bo = b.offsets || {}, om = {};
                for (var ok in globalChanges.offsets) om[ok] = bo[ok] !== undefined ? bo[ok] : null;
                p.offsets = om;
            } else {
                p[k] = b[k] !== undefined ? b[k] : null;
            }
        }
        return p;
    }
    function endReview(revert) {
        send();
        var p = revert ? revertPatch() : {};
        globalBefore = null; globalChanges = ({});
        if (Object.keys(p).length) { local = ({}); Store.patchMarquee(p, ""); }
    }
    function applyToScene() {
        var changes = JSON.parse(JSON.stringify(globalChanges)), sc = scene;
        send();
        Store.patchMarquee(changes, sc);
        endReview(true);
        layerPick = "scene";
    }
    function send() {
        flush.stop();
        var p = pending;
        pending = ({});
        if (Object.keys(p).length) Store.patchMarquee(p, pendingTarget);
    }
    function setNudge(val) {
        var ch = { "offsets": { [nudgeKey]: val } };
        if (marquee && marquee.offset !== undefined && marquee.offset !== null) ch.offset = null;
        edit(ch);
    }
    function nudge(dx, dy) {
        var o = currentOffset();
        var nx = Math.max(-16, Math.min(16, o[0] + dx));
        var ny = Math.max(-24, Math.min(24, o[1] + dy));
        setNudge(nx === 0 && ny === 0 ? null : [nx, ny]);
    }
    function fmtAge(ageS) {
        if (ageS === null || ageS === undefined) return "";
        var s = Math.max(0, Math.round(Number(ageS)));
        if (s < 60) return "just now";
        var mins = Math.round(s / 60);
        if (mins < 60) return mins + " min ago";
        var hrs = Math.round(mins / 60);
        return hrs + " hr ago";
    }
    function feedStatusLines() {
        var mq = Store.marquee;
        if (mq.config_enabled === false) return ["Live feeds disabled in config.toml"];
        var feeds = Store.obj(mq.feeds);
        var w = Store.obj(feeds.weather);
        var a = Store.obj(feeds.alerts);
        var n = Store.obj(feeds.news);
        var lines = [];
        if (w.enabled) {
            if (w.status === "no_location") {
                lines.push("Weather: set a location below");
            } else if (w.status === "error") {
                lines.push("Weather: " + (w.place ? w.place + " · " : "") + (w.error || "error"));
            } else if (w.status === "ok") {
                var wAge = fmtAge(w.age_s);
                lines.push("Weather: " + (w.place || "ok") + (wAge ? " · " + wAge : ""));
            } else {
                lines.push("Weather: " + (Store.marqueeOn ? (w.place ? w.place + " · updating…" : "updating…") : "paused (overlay off)"));
            }
        }
        if (a.status === "ok" && Number(a.count) > 0) {
            lines.push("Alerts: " + a.count + (Number(a.count) === 1 ? " active alert" : " active alerts"));
        }
        if (n.enabled) {
            var nLabel = String(n.source || "news").toUpperCase();
            if (n.status === "error") {
                lines.push(nLabel + " feed: " + (n.error || "error"));
            } else if (n.status === "ok") {
                var nAge = fmtAge(n.age_s);
                lines.push(nLabel + " feed: " + n.count + " headlines" + (nAge ? " · " + nAge : ""));
            } else {
                lines.push(nLabel + " feed: " + (Store.marqueeOn ? "updating…" : "paused (overlay off)"));
            }
        }
        return lines.length > 0 ? lines : ["Live feeds off (custom message only)"];
    }
    function feedStatusColor() {
        var mq = Store.marquee;
        if (mq.config_enabled === false) return Theme.dim;
        var feeds = Store.obj(mq.feeds);
        var w = Store.obj(feeds.weather);
        var n = Store.obj(feeds.news);
        if (w.status === "error" || n.status === "error") return Theme.errText;
        if (w.status === "ok" || n.status === "ok") return Theme.dim;
        return Theme.faint;
    }
    Timer { id: flush; interval: 220; onTriggered: ms.send() }

    component Choice: ColumnLayout {
        id: choice
        property string key; property string label; property var options
        Layout.fillWidth: true; spacing: 6
        SectionLabel { text: choice.label }
        SegmentedChoice {
            Layout.fillWidth: true; implicitHeight: 26; options: choice.options; current: String(ms.get(choice.key))
            onPicked: (v) => ms.edit({ [choice.key]: v })
        }
    }

    component PillChoice: ColumnLayout {
        id: pchoice
        property string key; property string label; property var options
        Layout.fillWidth: true; spacing: 6
        SectionLabel { text: pchoice.label }
        Flow {
            Layout.fillWidth: true; spacing: 4
            Repeater {
                model: pchoice.options || []
                Pill {
                    required property var modelData
                    readonly property string val: typeof modelData === "object" ? String(modelData.value) : String(modelData)
                    readonly property string lbl: typeof modelData === "object" ? (modelData.label || val) : val
                    text: lbl; size: 11; implicitHeight: 24
                    selected: val === String(ms.get(pchoice.key))
                    onClicked: ms.edit({ [pchoice.key]: val })
                }
            }
        }
    }

    component DebouncedText: ColumnLayout {
        id: dtxt
        property string key
        property string label
        property string placeholder: ""
        property int maxLen: 200
        readonly property string curVal: String(ms.get(key) || "")
        Layout.fillWidth: true; spacing: 4
        Text { text: dtxt.label; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } Layout.fillWidth: true }
        TextField {
            id: tf
            Layout.fillWidth: true
            placeholderText: dtxt.placeholder
            color: Theme.text; placeholderTextColor: Theme.faint
            font.pixelSize: 12
            selectByMouse: true
            maximumLength: dtxt.maxLen
            background: Rectangle {
                radius: 6; color: Theme.fill
                border.color: tf.activeFocus ? Theme.accentLine : Theme.line
            }
            function syncFromVal() {
                if (activeFocus) return;
                if (text !== dtxt.curVal) text = dtxt.curVal;
            }
            function commit() {
                commitTimer.stop();
                if (text !== dtxt.curVal) ms.edit({ [dtxt.key]: text });
            }
            Timer { id: commitTimer; interval: 650; onTriggered: tf.commit() }
            Component.onCompleted: syncFromVal()
            Connections {
                target: dtxt
                function onCurValChanged() { tf.syncFromVal(); }
            }
            onTextEdited: commitTimer.restart()
            onAccepted: { commit(); focus = false; }
            onActiveFocusChanged: if (!activeFocus) commit()
        }
    }

    spacing: 14
    ToggleSwitch {
        Layout.fillWidth: true; text: "Show marquee overlay"; checked: Store.marqueeOn
        onToggled: (next) => Store.setMarquee(next)
    }
    Hint { text: "Scrolls messages, weather and news on top of any scene, including Blank. Dims with the global brightness." }

    Rectangle {      // multi-line live feed status so errors are never cut off
        Layout.fillWidth: true
        implicitHeight: statusTxt.implicitHeight + 14
        radius: 6; color: Theme.fill; border.color: Theme.line
        Text {
            id: statusTxt
            anchors { fill: parent; margins: 7 }
            wrapMode: Text.WordWrap
            font.pixelSize: 11
            color: ms.feedStatusColor()
            text: ms.feedStatusLines().join("\n")
        }
    }

    ColumnLayout {
        Layout.fillWidth: true; spacing: 14
        enabled: Store.marqueeOn; opacity: Store.marqueeOn ? 1 : 0.5

        ColumnLayout {   // global vs per-scene layer switcher
            visible: ms.scene !== ""
            Layout.fillWidth: true; spacing: 6
            SectionLabel { text: "Options for" }
            SegmentedChoice {
                Layout.fillWidth: true; implicitHeight: 26; current: ms.editLayer
                options: [{ "value": "global", "label": "All scenes" }, { "value": "scene", "label": Store.sceneTitle(ms.scene) }]
                onPicked: (v) => ms.layerPick = v
            }
            RowLayout {
                spacing: 8
                Hint {
                    text: ms.editLayer === "scene"
                          ? (ms.own ? Store.sceneTitle(ms.scene) + " has its own marquee options."
                                    : "Showing the global options; a change here gives " + Store.sceneTitle(ms.scene) + " its own.")
                          : (ms.own ? Store.sceneTitle(ms.scene) + " has its own options, so these don't show on it."
                                    : "Used by every scene without its own options.")
                }
                Pill {
                    visible: ms.own !== null
                    text: "Use global"; size: 10; implicitHeight: 18; selected: true
                    onClicked: {
                        if (ms.pendingTarget !== ms.scene) ms.send();
                        else { flush.stop(); ms.pending = ({}); }
                        ms.local = ({});
                        ms.layerPick = "global";
                        Store.setOverride(ms.scene, "marquee", null);
                    }
                }
            }
        }

        Rectangle {      // reviewing global edits
            visible: ms.reviewing
            Layout.fillWidth: true; radius: 8
            implicitHeight: reviewCol.implicitHeight + 16
            color: "#28F59E0B"; border.color: "#4DF59E0B"
            ColumnLayout {
                id: reviewCol
                anchors { fill: parent; margins: 8 }
                spacing: 6
                Text {
                    Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.warn; font.pixelSize: 11
                    text: "These changes apply to all scenes. Keep them for every scene, or only for "
                          + Store.sceneTitle(ms.scene) + "?"
                }
                Flow {
                    Layout.fillWidth: true; spacing: 6
                    Pill { text: "Apply as global"; size: 11; implicitHeight: 24; selected: true; onClicked: ms.endReview(false) }
                    Pill { text: "Apply to " + Store.sceneTitle(ms.scene) + " only"; size: 11; implicitHeight: 24; onClicked: ms.applyToScene() }
                    Pill { text: "Cancel"; size: 11; implicitHeight: 24; flat: true; onClicked: ms.endReview(true) }
                }
            }
        }

        // --- Content ---
        Text { text: "Content"; color: Theme.accentText; font { pixelSize: 11; weight: Font.DemiBold; letterSpacing: 0.4 } }
        DebouncedText {
            key: "message"; label: "Message"; maxLen: 200
            placeholder: "Use | between messages, {sun} {heart} for icons"
        }
        ToggleSwitch {
            Layout.fillWidth: true; text: "Time & date"; checked: Boolean(ms.get("show_time"))
            onToggled: (next) => ms.edit({ "show_time": next })
        }
        ToggleSwitch {
            visible: Boolean(ms.get("show_time"))
            Layout.fillWidth: true; text: "24-hour time"; checked: Boolean(ms.get("clock_24h"))
            onToggled: (next) => ms.edit({ "clock_24h": next })
        }

        // --- Live info ---
        Rectangle { Layout.fillWidth: true; height: 1; color: "#14FFFFFF" }
        Text { text: "Live info"; color: Theme.accentText; font { pixelSize: 11; weight: Font.DemiBold; letterSpacing: 0.4 } }
        ToggleSwitch {
            Layout.fillWidth: true; text: "Weather"; checked: Boolean(ms.get("weather"))
            onToggled: (next) => ms.edit({ "weather": next })
        }
        DebouncedText {
            key: "location"; label: "Location"; maxLen: 40
            placeholder: "ZIP, postcode or city (weather, local news)"
        }
        Choice {
            visible: Boolean(ms.get("weather"))
            key: "units"; label: "Units"
            options: [{ "value": "auto", "label": "Auto" }, { "value": "f", "label": "°F" }, { "value": "c", "label": "°C" }]
        }
        PillChoice {
            key: "news"; label: "News"
            options: [
                { "value": "off", "label": "Off" },
                { "value": "bbc", "label": "BBC World" },
                { "value": "npr", "label": "NPR" },
                { "value": "guardian", "label": "Guardian" },
                { "value": "aljazeera", "label": "Al Jazeera" },
                { "value": "nyt", "label": "NY Times" },
                { "value": "cnbc", "label": "CNBC" },
                { "value": "ars", "label": "Ars Technica" },
                { "value": "verge", "label": "The Verge" },
                { "value": "wired", "label": "Wired" },
                { "value": "science", "label": "ScienceDaily" },
                { "value": "espn", "label": "ESPN" },
                { "value": "hn", "label": "Hacker News" },
                { "value": "local", "label": "Local news" },
                { "value": "custom", "label": "Custom" }
            ]
        }
        DebouncedText {
            visible: String(ms.get("news")) === "custom"
            key: "feed_url"; label: "Feed URLs"; maxLen: 400
            placeholder: "RSS/Atom or site URL (space or | separated)"
        }

        // --- Placement & Backdrop ---
        Rectangle { Layout.fillWidth: true; height: 1; color: "#14FFFFFF" }
        Text { text: "Placement & backdrop"; color: Theme.accentText; font { pixelSize: 11; weight: Font.DemiBold; letterSpacing: 0.4 } }
        Choice {
            visible: ms.styleName !== "stacked"
            key: "anchor"; label: "Position"
            options: [{ "value": "top", "label": "Top" }, { "value": "middle", "label": "Middle" }, { "value": "bottom", "label": "Bottom" }]
        }
        Choice {
            visible: ms.styleName === "stacked"
            key: "align"; label: "Alignment"
            options: [{ "value": "left", "label": "Left" }, { "value": "center", "label": "Center" }, { "value": "right", "label": "Right" }]
        }
        RowLayout {
            Layout.fillWidth: true; spacing: 10
            ColumnLayout {
                Layout.fillWidth: true; spacing: 1
                Text { text: "Nudge  " + ms.curOffset[0] + ", " + ms.curOffset[1]; color: Theme.dim; font.pixelSize: 11; Layout.fillWidth: true }
                Text { text: ms.nudgeLabel; color: Theme.faint; font.pixelSize: 10; elide: Text.ElideRight; Layout.fillWidth: true }
            }
            Row {
                spacing: 3
                Repeater {
                    model: [["◀", -1, 0], ["▲", 0, 1], ["●", 0, 0], ["▼", 0, -1], ["▶", 1, 0]]
                    Pill {
                        required property var modelData
                        width: 24; height: 22; size: 9; text: modelData[0]
                        onClicked: text === "●" ? ms.setNudge(null) : ms.nudge(modelData[1], modelData[2])
                    }
                }
            }
        }
        Choice { key: "blocking"; label: "Background"; options: ["none", "box", "shadow"] }
        BrightnessSlider {
            visible: ms.get("blocking") !== "none"
            Layout.fillWidth: true; Layout.topMargin: -6
            label: "Opacity"; syncKey: "marquee:opacity:" + ms.target; value: Number(ms.get("opacity")) / 100
            onCommitted: (val) => ms.edit({ "opacity": Math.round(val * 100) })
        }
        BrightnessSlider {
            Layout.fillWidth: true
            label: "Text brightness"; syncKey: "marquee:brightness:" + ms.target
            value: Math.min(0.98, Number(ms.get("brightness"))) / 0.98
            onCommitted: (val) => ms.edit({ "brightness": Math.round(val * 98) / 100 })
        }

        // --- Look & Motion ---
        Rectangle { Layout.fillWidth: true; height: 1; color: "#14FFFFFF" }
        Text { text: "Look & motion"; color: Theme.accentText; font { pixelSize: 11; weight: Font.DemiBold; letterSpacing: 0.4 } }
        PillChoice {
            key: "style"; label: "Motion"
            options: [
                { "value": "ticker", "label": "Ticker" },
                { "value": "cards", "label": "Cards" },
                { "value": "departure", "label": "Departure board" },
                { "value": "stacked", "label": "Vertical sign" },
                { "value": "drum", "label": "Rotating drum" },
                { "value": "wave", "label": "Wave" },
                { "value": "diagonal", "label": "Diagonal" }
            ]
        }
        ColumnLayout {
            visible: ms.styleName === "cards"
            Layout.fillWidth: true; spacing: 10
            ColumnLayout {
                Layout.fillWidth: true; spacing: 6
                SectionLabel { text: "Multi-page scroll" }
                SegmentedChoice {
                    Layout.fillWidth: true; implicitHeight: 26
                    current: String(Math.round(Number(ms.get("card_step"))))
                    options: [
                        { "value": "100", "label": "Full" },
                        { "value": "75", "label": "75%" },
                        { "value": "50", "label": "50%" },
                        { "value": "25", "label": "25%" }
                    ]
                    onPicked: (v) => ms.edit({ "card_step": Number(v) })
                }
            }
            ToggleSwitch {
                Layout.fillWidth: true; text: "Pan wide words horizontally"
                checked: Boolean(ms.get("card_pan"))
                onToggled: (next) => ms.edit({ "card_pan": next })
            }
        }
        ColumnLayout {
            visible: ms.styleName === "wave"
            Layout.fillWidth: true; spacing: 4
            RowLayout {
                Layout.fillWidth: true
                Text { text: "Wave amplitude"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } Layout.fillWidth: true }
                Text { text: Math.round(waveSlider.pressed ? waveSlider.value : Number(ms.get("wave_amp"))) + " px"; color: Theme.dim; font.pixelSize: 11 }
            }
            StyledSlider {
                id: waveSlider
                Layout.fillWidth: true; from: 1; to: 5; stepSize: 1
                value: Number(ms.get("wave_amp"))
                onPressedChanged: if (!pressed) ms.edit({ "wave_amp": Math.round(value) })
            }
        }
        ColumnLayout {
            visible: ms.styleName === "diagonal"
            Layout.fillWidth: true; spacing: 4
            RowLayout {
                Layout.fillWidth: true
                Text { text: "Diagonal angle"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } Layout.fillWidth: true }
                Text {
                    readonly property int deg: Math.round(diagSlider.pressed ? diagSlider.value : Number(ms.get("diag_angle")))
                    text: (deg > 0 ? "+" : "") + deg + "°"; color: Theme.dim; font.pixelSize: 11
                }
            }
            StyledSlider {
                id: diagSlider
                Layout.fillWidth: true; from: -45; to: 45; stepSize: 5
                value: Number(ms.get("diag_angle"))
                onPressedChanged: if (!pressed) ms.edit({ "diag_angle": Math.round(value) })
            }
        }
        ColumnLayout {
            visible: ms.styleName === "drum"
            Layout.fillWidth: true; spacing: 4
            RowLayout {
                Layout.fillWidth: true
                Text { text: "Drum magnification"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } Layout.fillWidth: true }
                Text { text: Number(drumSlider.pressed ? drumSlider.value : ms.get("drum_mag")).toFixed(1) + "x"; color: Theme.dim; font.pixelSize: 11 }
            }
            StyledSlider {
                id: drumSlider
                Layout.fillWidth: true; from: 1.0; to: 3.5; stepSize: 0.1
                value: Number(ms.get("drum_mag"))
                onPressedChanged: if (!pressed) ms.edit({ "drum_mag": Math.round(value * 10) / 10 })
            }
        }
        Choice {
            key: "orientation"; label: "Reading direction"
            options: [{ "value": "upright", "label": "Upright" }, { "value": "left", "label": "Left" }, { "value": "right", "label": "Right" }]
        }
        PillChoice {
            key: "font"; label: "Font"
            options: [
                { "value": "auto", "label": "Auto" },
                { "value": "tiny", "label": "Tiny 3x5" },
                { "value": "classic", "label": "Classic 5x7" },
                { "value": "bold", "label": "Bold 6x7" },
                { "value": "tall", "label": "Tall 5x11" },
                { "value": "big", "label": "Big 10x14" }
            ]
        }
        PillChoice {
            key: "theme"; label: "Theme"
            options: [
                { "value": "amber", "label": "Amber LED" },
                { "value": "broadway", "label": "Broadway" },
                { "value": "neon", "label": "Neon" },
                { "value": "matrix", "label": "Matrix" },
                { "value": "ice", "label": "Ice" },
                { "value": "sunset", "label": "Sunset" },
                { "value": "rainbow", "label": "Rainbow" },
                { "value": "vaporwave", "label": "Vaporwave" },
                { "value": "custom", "label": "Custom color" }
            ]
        }
        RowLayout {
            visible: String(ms.get("theme")) === "custom"
            Layout.fillWidth: true; spacing: 8
            Text { text: "Text color"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } Layout.fillWidth: true }
            Pill {
                implicitWidth: 34; implicitHeight: 24
                rgb: Array.isArray(ms.get("color")) ? ms.get("color") : [255, 180, 60]
                onClicked: picker.openFor("Text color", rgb, (c) => ms.edit({ "color": c }))
            }
        }
        ToggleSwitch {
            Layout.fillWidth: true; text: "Smooth motion"; checked: Boolean(ms.get("smooth"))
            onToggled: (next) => ms.edit({ "smooth": next })
        }
        ColumnLayout {
            Layout.fillWidth: true; spacing: 4
            RowLayout {
                Layout.fillWidth: true
                Text { text: "Speed"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } Layout.fillWidth: true }
                Text { text: Number(spdSlider.pressed ? spdSlider.value : ms.get("speed")).toFixed(2) + "x"; color: Theme.dim; font.pixelSize: 11 }
            }
            StyledSlider {
                id: spdSlider
                Layout.fillWidth: true; from: 0.25; to: 3.0; stepSize: 0.25
                value: Number(ms.get("speed"))
                onPressedChanged: if (!pressed) ms.edit({ "speed": Math.round(value * 4) / 4 })
            }
        }
        ColumnLayout {
            Layout.fillWidth: true; spacing: 4
            RowLayout {
                Layout.fillWidth: true
                Text { text: "Pause on fit"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } Layout.fillWidth: true }
                Text { text: Number(holdSlider.pressed ? holdSlider.value : ms.get("hold")).toFixed(1) + "s"; color: Theme.dim; font.pixelSize: 11 }
            }
            StyledSlider {
                id: holdSlider
                Layout.fillWidth: true; from: 0; to: 10; stepSize: 0.5
                value: Number(ms.get("hold"))
                onPressedChanged: if (!pressed) ms.edit({ "hold": Math.round(value * 2) / 2 })
            }
        }

        // --- Display mode ---
        Choice {
            key: "behavior"; label: "Display mode"
            options: [{ "value": "always", "label": "Always" }, { "value": "periodic", "label": "Periodic" }]
        }
        ColumnLayout {
            visible: String(ms.get("behavior")) === "periodic"
            Layout.fillWidth: true; spacing: 6
            RowLayout {
                Layout.fillWidth: true
                Text { text: "Every"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } Layout.fillWidth: true }
                Text { text: Math.round(perSlider.pressed ? perSlider.value : Number(ms.get("period_s"))) + "s"; color: Theme.dim; font.pixelSize: 11 }
            }
            StyledSlider {
                id: perSlider
                Layout.fillWidth: true; from: 30; to: 1800; stepSize: 30
                value: Math.max(30, Math.min(1800, Number(ms.get("period_s"))))
                onPressedChanged: if (!pressed) ms.edit({ "period_s": Math.round(value) })
            }
            RowLayout {
                Layout.fillWidth: true
                Text { text: "Show for"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } Layout.fillWidth: true }
                Text { text: Math.round(shwSlider.pressed ? shwSlider.value : Number(ms.get("show_s"))) + "s"; color: Theme.dim; font.pixelSize: 11 }
            }
            StyledSlider {
                id: shwSlider
                Layout.fillWidth: true; from: 5; to: 300; stepSize: 5
                value: Math.max(5, Math.min(300, Number(ms.get("show_s"))))
                onPressedChanged: if (!pressed) ms.edit({ "show_s": Math.round(value) })
            }
        }
    }

    ColorPickerPopup { id: picker }
}
