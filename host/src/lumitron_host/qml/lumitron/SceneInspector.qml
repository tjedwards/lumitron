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
    // An option with "show_if": [keys] shows only while every one of those options is on / non-null.
    function shown(opt) {
        var keys = Array.isArray(opt.show_if) ? opt.show_if : (opt.show_if ? [opt.show_if] : []);
        for (var i = 0; i < keys.length; i++) {
            var dep = sceneOptions.find((o) => o.key === keys[i]);
            if (!dep || !Boolean(paramVal(dep))) return false;
        }
        return true;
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
                        required property var modelData
                        readonly property var opt: modelData
                        readonly property var curVal: insp.paramVal(opt)
                        visible: insp.shown(opt)
                        Layout.fillWidth: true; spacing: 6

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

        ScrollView {     // the clock options scroll when the window is short
            visible: insp.isOverlay
            Layout.fillWidth: true; Layout.fillHeight: true
            contentWidth: availableWidth; clip: true
            ClockSettings { width: parent.width - 8; enabled: Store.editable }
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
