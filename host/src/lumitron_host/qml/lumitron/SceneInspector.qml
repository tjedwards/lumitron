import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Right-hand inspector for the clicked scene (header, mirror control, brightness / HDR relative
// to the global level) or the clock overlay (its options).
Card {
    id: insp
    readonly property var entry: Store.inspected || ({})
    readonly property bool isOverlay: entry.isOverlay === true
    readonly property var sceneOverride: Store.obj(Store.obj(Store.settings.scenes)[entry.name])
    readonly property var sceneParams: Store.obj(sceneOverride.params)
    readonly property var sceneOptions: Array.isArray(entry.options) ? entry.options : []
    readonly property string screenState: Store.screenState
    function has(key) { return sceneOverride[key] !== null && sceneOverride[key] !== undefined; }
    function hasParam(key) { return sceneParams[key] !== null && sceneParams[key] !== undefined; }
    function paramVal(opt) { return hasParam(opt.key) ? sceneParams[opt.key] : opt["default"]; }
    function hasAnyParam() { return Object.keys(sceneParams).length > 0; }
    // An option with "show_if": [keys] shows only while every one of those options is on / non-null;
    // "show_if": {key: value | [values]} shows only while each option's current value matches one of the values.
    function shown(opt) {
        var cond = opt.show_if;
        if (!cond) return true;
        if (typeof cond === "object" && !Array.isArray(cond)) {
            var ckeys = Object.keys(cond);
            for (var j = 0; j < ckeys.length; j++) {
                var ck = ckeys[j];
                var depObj = sceneOptions.find((o) => o.key === ck);
                if (!depObj) return false;
                var cur = paramVal(depObj);
                var wanted = Array.isArray(cond[ck]) ? cond[ck] : [cond[ck]];
                var matched = false;
                for (var m = 0; m < wanted.length; m++) {
                    var w = wanted[m];
                    if (typeof w === "boolean" ? Boolean(cur) === w : (cur === w || String(cur) === String(w))) {
                        matched = true;
                        break;
                    }
                }
                if (!matched) return false;
            }
            return true;
        }
        var keys = Array.isArray(cond) ? cond : [cond];
        for (var i = 0; i < keys.length; i++) {
            var dep = sceneOptions.find((o) => o.key === keys[i]);
            if (!dep || !Boolean(paramVal(dep))) return false;
        }
        return true;
    }
    function showGroupHeader(idx) {
        var opt = sceneOptions[idx];
        if (!opt || !opt.group) return false;
        for (var i = idx - 1; i >= 0; i--) {
            if (shown(sceneOptions[i])) {
                return (sceneOptions[i].group || "") !== opt.group;
            }
        }
        return true;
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
    function marqueeStatusText() {
        var mq = Store.marquee;
        if (mq.config_enabled === false) return "Live feeds disabled in config.toml";
        var feeds = Store.obj(mq.feeds);
        var w = Store.obj(feeds.weather);
        var a = Store.obj(feeds.alerts);
        var n = Store.obj(feeds.news);
        var parts = [];
        if (w.enabled) {
            if (w.status === "no_location") {
                parts.push("Set a location to show weather");
            } else if (w.status === "error") {
                parts.push("Weather: " + (w.place ? w.place + " · " : "") + (w.error || "error"));
            } else if (w.status === "ok") {
                var wAge = fmtAge(w.age_s);
                parts.push("Weather: " + (w.place || "ok") + (wAge ? " · updated " + wAge : ""));
            } else if (w.status === "idle") {
                parts.push("Weather: " + (w.place ? w.place + " · updating…" : "waiting for update"));
            }
        }
        if (a.status === "ok" && Number(a.count) > 0) {
            parts.push(a.count + (Number(a.count) === 1 ? " alert" : " alerts"));
        }
        if (n.enabled) {
            var nLabel = String(n.source || "news").toUpperCase();
            if (n.status === "error") {
                parts.push(nLabel + ": " + (n.error || "error"));
            } else if (n.status === "ok") {
                var nAge = fmtAge(n.age_s);
                parts.push(nLabel + ": " + n.count + " items" + (nAge && parts.length === 0 ? " · updated " + nAge : ""));
            } else if (parts.length === 0) {
                parts.push(nLabel + ": waiting for update");
            }
        }
        return parts.length > 0 ? parts.join(" · ") : "Live feeds off";
    }
    function marqueeStatusColor() {
        var mq = Store.marquee;
        if (mq.config_enabled === false) return Theme.dim;
        var feeds = Store.obj(mq.feeds);
        var w = Store.obj(feeds.weather);
        var n = Store.obj(feeds.news);
        if (w.status === "error" || n.status === "error") return Theme.errText;
        if (w.status === "ok" || n.status === "ok") return Theme.dim;
        return Theme.faint;
    }
    function shortChoices(choices) {
        if (!Array.isArray(choices) || choices.length > 4) return false;
        for (var i = 0; i < choices.length; i++) {
            var lbl = typeof choices[i] === "object" ? (choices[i].label || choices[i].value || "") : String(choices[i]);
            if (lbl.length > 10) return false;
        }
        return true;
    }
    function fmtNum(v, step, unit) {
        var n = Number(v);
        var s = (step && step < 1) ? n.toFixed(step < 0.1 ? 2 : 1) : String(Math.round(n));
        return unit ? s + unit : s;
    }

    ColumnLayout {
        visible: Store.inspected !== null
        Layout.fillWidth: true; Layout.fillHeight: true
        spacing: 16

        RowLayout {      // header: thumbnail, title, badges
            spacing: 12
            SceneThumb {
                implicitWidth: 42; implicitHeight: 62
                name: insp.entry.name || ""; title: insp.entry.title || ""; source: insp.entry.thumb || ""; tint: insp.entry.color || ""
            }
            ColumnLayout {
                spacing: 6
                Text {
                    Layout.fillWidth: true; text: insp.entry.title || insp.entry.name || ""; elide: Text.ElideRight
                    color: Theme.strong; font { pixelSize: 16; weight: Font.DemiBold }
                }
                Flow {
                    Layout.fillWidth: true
                    spacing: 5
                    Badge {
                        readonly property string kind: insp.entry.kind || "scene"
                        text: kind.charAt(0).toUpperCase() + kind.slice(1)
                        tint: insp.isOverlay || kind === "live" ? Theme.accent : Theme.dim
                    }
                    Badge { visible: insp.entry.hdr === true; text: "HDR" }
                    Badge {
                        visible: !insp.isOverlay && Store.sceneSupports(insp.entry, "portrait") && !Store.sceneSupports(insp.entry, "landscape")
                        text: "Portrait only"; tint: Store.isLandscape ? Theme.warn : Theme.dim
                    }
                    Badge {
                        visible: !insp.isOverlay && !Store.sceneSupports(insp.entry, "portrait") && Store.sceneSupports(insp.entry, "landscape")
                        text: "Landscape only"; tint: !Store.isLandscape ? Theme.warn : Theme.dim
                    }
                    Badge {
                        visible: !insp.isOverlay && Store.reported.scene === insp.entry.name && !Store.switchingTo(insp.entry.name)
                        text: "Active"; solid: true
                    }
                    Badge { visible: !insp.isOverlay && Store.switchingTo(insp.entry.name); text: "Switching…" }
                    Badge {      // "random": the scene it is playing this round
                        visible: !insp.isOverlay && insp.entry.name === "random" && Store.reported.scene === "random"
                                 && typeof Store.reported.playing === "string" && Store.reported.playing !== ""
                        text: visible ? "Now: " + Store.sceneTitle(Store.reported.playing) : ""
                    }
                }
            }
        }
        Rectangle { Layout.fillWidth: true; height: 1; color: "#14FFFFFF" }

        ScrollView {     // scene controls scroll when a scene has several options
            visible: !insp.isOverlay
            Layout.fillWidth: true; Layout.fillHeight: true
            contentWidth: availableWidth; clip: true
            ColumnLayout {
                width: parent.width - 8
                spacing: 14

                Rectangle {      // screen mirror: state + start / stop
                    visible: insp.entry.name === "screen"
                    Layout.fillWidth: true; implicitHeight: 40; radius: 8
                    color: insp.screenState !== "off" ? "#1638BDF8" : Theme.fill
                    border.color: insp.screenState !== "off" ? "#4D38BDF8" : Theme.line
                    RowLayout {
                        anchors { fill: parent; margins: 8 }
                        spacing: 8
                        Rectangle {
                            width: 7; height: 7; radius: 3.5
                            color: insp.screenState === "streaming" ? Theme.ok : insp.screenState !== "off" ? Theme.accent : Theme.faint
                        }
                        Text {
                            Layout.fillWidth: true; color: Theme.text; font.pixelSize: 12
                            text: ({ "streaming": "Mirror streaming", "selecting": "Selecting region…", "starting": "Starting mirror…" })[insp.screenState]
                                  || "Mirror off"
                        }
                        Pill {
                            text: insp.screenState === "off" ? "Start" : "Stop"
                            size: 11; implicitHeight: 24; selected: true
                            onClicked: Store.screenAction(insp.screenState === "off" ? "toggle" : "stop")
                        }
                    }
                }

                ScreenRecentSection {
                    visible: insp.entry.name === "screen"
                    Layout.fillWidth: true
                }

                Rectangle {      // marquee: single-line live feed status
                    visible: insp.entry.name === "marquee"
                    Layout.fillWidth: true; implicitHeight: 28; radius: 6
                    color: Theme.fill; border.color: Theme.line
                    Text {
                        anchors { fill: parent; leftMargin: 8; rightMargin: 8 }
                        verticalAlignment: Text.AlignVCenter
                        elide: Text.ElideRight
                        font.pixelSize: 11
                        color: insp.marqueeStatusColor()
                        text: insp.marqueeStatusText()
                    }
                }

                Repeater {       // per-scene brightness / HDR, relative to the global level (panel: scene x global)
                    model: [{ "key": "brightness", "label": "Brightness" }, { "key": "hdr", "label": "HDR" }]
                    BrightnessSlider {
                        required property var modelData
                        readonly property string key: modelData.key
                        visible: key === "brightness" || insp.entry.hdr === true
                        enabled: Store.editable
                        Layout.fillWidth: true
                        label: modelData.label; syncKey: insp.entry.name + ":" + key
                        value: insp.has(key) ? Number(insp.sceneOverride[key]) : globalValue
                        globalValue: 1.0     // relative: no override = 100 % of the global level
                        isOverride: insp.has(key)
                        onCommitted: (val) => Store.setOverride(insp.entry.name, key, val)
                        onResetToGlobal: Store.setOverride(insp.entry.name, key, null)
                    }
                }
                RowLayout {      // the scene's own clock options (edited in the clock inspector while it plays)
                    visible: Store.sceneClock(insp.entry.name) !== null
                    Layout.fillWidth: true; spacing: 8
                    Text { text: "Clock"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } }
                    Text { text: "own options"; color: "#FFAA5A"; Layout.fillWidth: true; font.pixelSize: 11 }
                    Pill {
                        text: "Use global"; size: 10; implicitHeight: 18; selected: true
                        enabled: Store.editable
                        onClicked: Store.setOverride(insp.entry.name, "clock", null)
                    }
                }
                RowLayout {      // the scene's own marquee options (edited in the marquee inspector while it plays)
                    visible: Store.sceneMarquee(insp.entry.name) !== null
                    Layout.fillWidth: true; spacing: 8
                    Text { text: "Marquee"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } }
                    Text { text: "own options"; color: "#FFB43C"; Layout.fillWidth: true; font.pixelSize: 11 }
                    Pill {
                        text: "Use global"; size: 10; implicitHeight: 18; selected: true
                        enabled: Store.editable
                        onClicked: Store.setOverride(insp.entry.name, "marquee", null)
                    }
                }

                Rectangle { visible: insp.sceneOptions.length > 0; Layout.fillWidth: true; height: 1; color: "#14FFFFFF" }
                RowLayout {
                    visible: insp.sceneOptions.length > 0
                    Layout.fillWidth: true; spacing: 8
                    SectionLabel { text: "Scene options"; Layout.fillWidth: true }
                    Pill {
                        visible: insp.hasAnyParam()
                        text: "Reset"; size: 10; implicitHeight: 18; selected: true
                        enabled: Store.editable
                        onClicked: Store.resetSceneParams(insp.entry.name)
                    }
                }
                Repeater {
                    model: insp.sceneOptions
                    ColumnLayout {
                        id: optItem
                        required property int index
                        required property var modelData
                        readonly property var opt: modelData
                        readonly property var curVal: insp.paramVal(opt)
                        visible: insp.shown(opt)
                        Layout.fillWidth: true; spacing: 6

                        // group sub-header when an option's `group` differs from the previous visible option's
                        Rectangle {
                            visible: insp.showGroupHeader(optItem.index) && optItem.index > 0
                            Layout.fillWidth: true; Layout.topMargin: 4
                            height: 1; color: "#14FFFFFF"
                        }
                        Text {
                            visible: insp.showGroupHeader(optItem.index)
                            text: opt.group || ""
                            color: Theme.accentText
                            font { pixelSize: 11; weight: Font.DemiBold; letterSpacing: 0.4 }
                        }

                        // text: single-line field, committed on Enter / focus loss
                        Text {
                            visible: opt.type === "text"
                            text: opt.label || opt.key; color: Theme.text
                            font { pixelSize: 12; weight: Font.Medium }
                            Layout.fillWidth: true
                        }
                        TextField {
                            id: txtField
                            visible: opt.type === "text"
                            enabled: Store.editable
                            Layout.fillWidth: true
                            placeholderText: opt.placeholder || ""
                            color: Theme.text; placeholderTextColor: Theme.faint
                            font.pixelSize: 12
                            selectByMouse: true
                            maximumLength: opt.max_len !== undefined ? Number(opt.max_len) : 200
                            background: Rectangle {
                                radius: 6; color: Theme.fill
                                border.color: txtField.activeFocus ? Theme.accentLine : Theme.line
                            }
                            function syncFromParam() {
                                if (activeFocus) return;
                                var v = optItem.curVal !== undefined && optItem.curVal !== null ? String(optItem.curVal) : "";
                                if (text !== v) text = v;
                            }
                            function commit() {
                                txtCommitTimer.stop();
                                var cur = optItem.curVal !== undefined && optItem.curVal !== null ? String(optItem.curVal) : "";
                                if (text !== cur) Store.setSceneParam(insp.entry.name, opt.key, text);
                            }
                            Timer { id: txtCommitTimer; interval: 650; onTriggered: txtField.commit() }
                            Component.onCompleted: syncFromParam()
                            Connections {
                                target: optItem
                                function onCurValChanged() { txtField.syncFromParam(); }
                            }
                            onTextEdited: txtCommitTimer.restart()
                            onAccepted: { commit(); focus = false; }
                            onActiveFocusChanged: if (!activeFocus) commit()
                        }

                        // choice: segmented control for <=4 short items, wrapping pills otherwise
                        SectionLabel { visible: opt.type === "choice"; text: opt.label || opt.key }
                        SegmentedChoice {
                            visible: opt.type === "choice" && insp.shortChoices(opt.choices)
                            enabled: Store.editable
                            Layout.fillWidth: true; implicitHeight: 26
                            options: opt.choices || []
                            current: String(optItem.curVal !== undefined ? optItem.curVal : "")
                            onPicked: (v) => Store.setSceneParam(insp.entry.name, opt.key, v)
                        }
                        Flow {
                            visible: opt.type === "choice" && !insp.shortChoices(opt.choices)
                            Layout.fillWidth: true; spacing: 4
                            Repeater {
                                model: (opt.type === "choice" && !insp.shortChoices(opt.choices)) ? (opt.choices || []) : []
                                Pill {
                                    required property var modelData
                                    readonly property string val: typeof modelData === "object" ? String(modelData.value) : String(modelData)
                                    readonly property string lbl: typeof modelData === "object" ? (modelData.label || val) : (val.charAt(0).toUpperCase() + val.slice(1))
                                    text: lbl; size: 11; implicitHeight: 24; enabled: Store.editable
                                    selected: val === String(optItem.curVal !== undefined ? optItem.curVal : "")
                                    onClicked: Store.setSceneParam(insp.entry.name, opt.key, val)
                                }
                            }
                        }

                        // number: labeled slider
                        RowLayout {
                            visible: opt.type === "number"
                            Layout.fillWidth: true; spacing: 8
                            Text {
                                text: opt.label || opt.key; color: Theme.text
                                font { pixelSize: 12; weight: Font.Medium }
                                Layout.fillWidth: true
                            }
                            Text {
                                text: insp.fmtNum(numSlider.pressed ? numSlider.value : optItem.curVal, opt.step, opt.unit)
                                color: insp.hasParam(opt.key) ? Theme.accentText : Theme.dim; font.pixelSize: 11
                            }
                        }
                        StyledSlider {
                            id: numSlider
                            visible: opt.type === "number"
                            enabled: Store.editable
                            Layout.fillWidth: true
                            from: opt.min !== undefined ? Number(opt.min) : 0
                            to: opt.max !== undefined ? Number(opt.max) : 1
                            stepSize: opt.step !== undefined ? Number(opt.step) : 0
                            value: optItem.curVal !== undefined ? Number(optItem.curVal) : from
                            onPressedChanged: if (!pressed) {
                                var v = stepSize > 0 ? Math.round(value / stepSize) * stepSize : value;
                                v = Math.round(v * 1000) / 1000;
                                Store.setSceneParam(insp.entry.name, opt.key, v);
                            }
                        }

                        // bool: toggle switch
                        ToggleSwitch {
                            visible: opt.type === "bool"
                            enabled: Store.editable
                            Layout.fillWidth: true
                            text: opt.label || opt.key
                            checked: Boolean(optItem.curVal)
                            onToggled: (next) => Store.setSceneParam(insp.entry.name, opt.key, next)
                        }

                        // color: RGB swatch (or crossed-out when nullable & unset) + ColorPickerPopup
                        RowLayout {
                            visible: opt.type === "color"
                            Layout.fillWidth: true; spacing: 8
                            readonly property bool canDisable: opt.nullable === true || opt["default"] === null
                            readonly property bool isNull: canDisable && !Array.isArray(optItem.curVal)
                            Text {
                                text: opt.label || opt.key; color: Theme.text
                                font { pixelSize: 12; weight: Font.Medium }
                                Layout.fillWidth: true
                            }
                            Pill {
                                implicitWidth: 34; implicitHeight: 24; enabled: Store.editable
                                rgb: parent.isNull ? null : (Array.isArray(optItem.curVal) ? optItem.curVal : [255, 255, 255])
                                crossedOut: parent.isNull
                                tip: parent.isNull ? "Off" : ""
                                onClicked: sceneColorPicker.openFor(
                                    opt.label || opt.key,
                                    parent.isNull ? null : rgb,
                                    (c) => Store.setSceneParam(insp.entry.name, opt.key, c),
                                    parent.canDisable
                                )
                            }
                        }
                    }
                }
            }
        }
        ColorPickerPopup { id: sceneColorPicker }

        ScrollView {     // overlay options (clock / marquee) scroll when the window is short
            visible: insp.isOverlay
            Layout.fillWidth: true; Layout.fillHeight: true
            contentWidth: availableWidth; clip: true
            ColumnLayout {
                width: parent.width - 8
                spacing: 0
                ClockSettings {
                    visible: insp.entry.name === "clock"
                    Layout.fillWidth: true; enabled: Store.editable
                }
                MarqueeSettings {
                    visible: insp.entry.name === "marquee"
                    Layout.fillWidth: true; enabled: Store.editable
                }
            }
        }
    }

    ColumnLayout {   // nothing to inspect yet
        visible: Store.inspected === null
        Layout.fillWidth: true; Layout.alignment: Qt.AlignVCenter
        spacing: 6
        Text { Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; text: "Select a tile"; color: Theme.dim; font.pixelSize: 13 }
        Hint { horizontalAlignment: Text.AlignHCenter; text: "Click a scene or overlay to inspect and adjust its settings." }
    }
}
