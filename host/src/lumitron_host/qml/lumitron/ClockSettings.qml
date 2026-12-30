import QtQuick
import QtQuick.Layouts

// Clock overlay options (plan 3.9). Two layers: the global options, and the playing scene's own
// options, which replace the global ones for that scene (scenes.<name>.clock). Edits merge for
// 220 ms and go out as one partial patch (PUT /lumitron/overlay/clock, with "scene" for the scene
// layer; its first edit starts from a copy of the global options); shown values are the daemon's
// with unconfirmed edits on top.
ColumnLayout {
    id: cs
    readonly property string scene: Store.playingScene
    readonly property var own: Store.sceneClock(scene)    // the scene's own options, or null
    property string layerPick: ""         // "global" / "scene" picked by hand; "" = follow the scene
    readonly property string editLayer: layerPick || (own ? "scene" : "global")
    readonly property string target: editLayer === "scene" ? scene : ""     // where edits go ("" = global)
    readonly property var globalClock: Store.overlays.clock               // options, or false when off
    readonly property var clock: target && own ? own : globalClock
    // what the panel assumes for a missing key (ov_clock.py DEFAULTS)
    readonly property var defaults: ({ "layout": "stack", "anchor": "tr", "offset": [0, 0], "sep": "blink",
                                       "seconds": "off", "blocking": "box", "opacity": 70, "format": "12h" })
    property var local: ({})              // edits the daemon has not confirmed yet
    property var pending: ({})            // edits waiting for the timer
    property string pendingTarget: ""
    // Edits to the global options while a scene plays go out live (the panel previews them), but stay
    // under review until "Apply as global", "Apply to <scene> only" or "Cancel" (which puts them back).
    property var globalBefore: null       // the global options when the first reviewed edit was made
    property var globalChanges: ({})      // every reviewed edit since, merged
    readonly property bool reviewing: globalBefore !== null
    onClockChanged: if (!flush.running) local = ({})
    onSceneChanged: layerPick = ""
    onTargetChanged: { send(); local = ({}); picker.close(); }  // a layer switch never carries edits across

    function get(key) {
        if (local[key] !== undefined) return local[key] !== null ? local[key] : defaults[key];
        if (key === "opacity" && clock && (clock.opacity === undefined || clock.opacity === null)
                && typeof clock.box_pct === "number")
            return 100 - clock.box_pct;   // the legacy form
        return clock && clock[key] !== undefined && clock[key] !== null ? clock[key] : defaults[key];
    }
    readonly property string nudgeKey: get("layout") + ":" + get("anchor")
    function effectiveOffsets() {
        var out = Object.assign({}, (clock && clock.offsets) || {});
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
    function rgbOf(key) { return (local.colors || {})[key] || (clock && clock.colors && clock.colors[key]) || [255, 196, 140]; }
    function merged(o, changes) {       // a new object; colors & offsets merge per key, like the daemon does
        var r = Object.assign({}, o, changes);
        if (changes.colors) r.colors = Object.assign({}, o.colors, changes.colors);
        if (changes.offsets) r.offsets = Object.assign({}, o.offsets, changes.offsets);
        return r;
    }
    function edit(changes) {
        if (target !== pendingTarget) send();
        pendingTarget = target;
        if (target === "" && scene !== "") {
            if (globalBefore === null) globalBefore = JSON.parse(JSON.stringify(globalClock || {}));
            globalChanges = merged(globalChanges, changes);
        }
        local = merged(local, changes); pending = merged(pending, changes); flush.restart();
    }
    // The patch that puts the reviewed keys back as they were (null = the key was unset: panel default).
    function revertPatch() {
        var b = globalBefore || {}, p = {};
        for (var k in globalChanges) {
            if (k === "colors") {
                var bc = b.colors || {}, c = {};
                for (var ck in globalChanges.colors) c[ck] = bc[ck] !== undefined ? bc[ck] : null;
                p.colors = c;
            } else if (k === "offsets") {
                var bo = b.offsets || {}, om = {};
                for (var ok in globalChanges.offsets) om[ok] = bo[ok] !== undefined ? bo[ok] : null;
                p.offsets = om;
            } else if (k === "opacity" && (b.opacity === undefined || b.opacity === null) && typeof b.box_pct === "number") {
                p.box_pct = b.box_pct;      // the legacy form it was stored in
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
        if (Object.keys(p).length) { local = ({}); Store.patchClock(p, ""); }
    }
    function applyToScene() {
        var changes = JSON.parse(JSON.stringify(globalChanges)), sc = scene;
        send();
        // the scene's own options = global + these edits, whichever order the daemon sees the two patches in
        Store.patchClock(changes, sc);
        endReview(true);
        layerPick = "scene";
    }
    function send() {
        flush.stop();
        var p = pending;
        pending = ({});
        if (Object.keys(p).length) Store.patchClock(p, pendingTarget);
    }
    function setNudge(val) {
        var ch = { "offsets": { [nudgeKey]: val } };
        if (clock && clock.offset !== undefined && clock.offset !== null) ch.offset = null;
        edit(ch);
    }
    function nudge(dx, dy) {
        var o = currentOffset();
        var nx = Math.max(-10, Math.min(10, o[0] + dx));
        var ny = Math.max(-10, Math.min(10, o[1] + dy));
        setNudge(nx === 0 && ny === 0 ? null : [nx, ny]);
    }
    Timer { id: flush; interval: 220; onTriggered: cs.send() }

    component Choice: ColumnLayout {
        id: choice
        property string key; property string label; property var options
        Layout.fillWidth: true; spacing: 6
        SectionLabel { text: choice.label }
        SegmentedChoice {
            Layout.fillWidth: true; implicitHeight: 26; options: choice.options; current: cs.get(choice.key)
            onPicked: (v) => cs.edit({ [choice.key]: v })
        }
    }

    spacing: 14
    ToggleSwitch {
        Layout.fillWidth: true; text: "Show clock overlay"; checked: Store.clockOn
        onToggled: (next) => Store.setClock(next)
    }
    Hint { text: "Draws the time on top of any scene, including Blank. Dims with the global brightness." }
    Hint {
        visible: Store.panelOnline && Store.reported.time_valid === false && Store.clockOn
        color: "#FBBF24"; text: "Waiting for the panel to sync its clock over Wi-Fi."
    }

    ColumnLayout {       // the options, dimmed while the clock is off
        Layout.fillWidth: true; spacing: 14
        enabled: Store.clockOn; opacity: Store.clockOn ? 1 : 0.5

        ColumnLayout {   // which options the edits below change
            visible: cs.scene !== ""
            Layout.fillWidth: true; spacing: 6
            SectionLabel { text: "Options for" }
            SegmentedChoice {
                Layout.fillWidth: true; implicitHeight: 26; current: cs.editLayer
                options: [{ "value": "global", "label": "All scenes" }, { "value": "scene", "label": Store.sceneTitle(cs.scene) }]
                onPicked: (v) => cs.layerPick = v
            }
            RowLayout {
                spacing: 8
                Hint {
                    text: cs.editLayer === "scene"
                          ? (cs.own ? Store.sceneTitle(cs.scene) + " has its own clock options."
                                    : "Showing the global options; a change here gives " + Store.sceneTitle(cs.scene) + " its own.")
                          : (cs.own ? Store.sceneTitle(cs.scene) + " has its own options, so these don't show on it."
                                    : "Used by every scene without its own options.")
                }
                Pill {
                    visible: cs.own !== null
                    text: "Use global"; size: 10; implicitHeight: 18; selected: true
                    onClicked: {     // unsent edits to the scene's options are dropped with them
                        if (cs.pendingTarget !== cs.scene) cs.send();
                        else { flush.stop(); cs.pending = ({}); }
                        cs.local = ({});
                        cs.layerPick = "global";   // not "": the scene's options are still there until the next poll
                        Store.setOverride(cs.scene, "clock", null);
                    }
                }
            }
        }

        Rectangle {      // reviewing edits to the global options
            visible: cs.reviewing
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
                          + Store.sceneTitle(cs.scene) + "?"
                }
                Flow {
                    Layout.fillWidth: true; spacing: 6
                    Pill { text: "Apply as global"; size: 11; implicitHeight: 24; selected: true; onClicked: cs.endReview(false) }
                    Pill { text: "Apply to " + Store.sceneTitle(cs.scene) + " only"; size: 11; implicitHeight: 24; onClicked: cs.applyToScene() }
                    Pill { text: "Cancel"; size: 11; implicitHeight: 24; flat: true; onClicked: cs.endReview(true) }
                }
            }
        }

        Choice { key: "layout"; label: "Size"; options: ["row", "stack", "large"] }

        SectionLabel { text: "Position" }
        RowLayout {
            Layout.topMargin: -8
            spacing: 14
            Grid {           // 3x3 anchors; the side-middle cells stay empty
                columns: 3; spacing: 3
                Repeater {       // [anchor, x, y]: where the clock sits, 0 / 0.5 / 1 of the cell
                    model: [["tl", 0, 0], ["top", 0.5, 0], ["tr", 1, 0], ["", 0, 0], ["center", 0.5, 0.5], ["", 0, 0],
                            ["bl", 0, 1], ["bottom", 0.5, 1], ["br", 1, 1]]
                    Pill {
                        required property var modelData
                        width: 34; height: 26
                        opacity: modelData[0] ? 1 : 0
                        enabled: modelData[0] !== ""
                        selected: enabled && cs.get("anchor") === modelData[0]
                        onClicked: cs.edit({ "anchor": modelData[0] })
                        Rectangle {  // where the clock sits in the cell
                            width: modelData[1] === 0.5 && modelData[2] !== 0.5 ? 14 : 6; height: 4; radius: 2
                            x: 4 + modelData[1] * (parent.width - width - 8); y: 4 + modelData[2] * (parent.height - height - 8)
                            color: parent.selected ? Theme.accentText : Theme.faint
                        }
                    }
                }
            }
            Column {
                spacing: 3
                Text { text: "Nudge  " + cs.curOffset[0] + ", " + cs.curOffset[1]; color: Theme.dim; font.pixelSize: 11 }
                Text { text: cs.get("layout") + " · " + cs.get("anchor"); color: Theme.faint; font.pixelSize: 10 }
                Grid {
                    columns: 3; spacing: 3
                    Repeater {
                        model: [["", 0, 0], ["▲", 0, 1], ["", 0, 0], ["◀", -1, 0], ["●", 0, 0], ["▶", 1, 0], ["", 0, 0], ["▼", 0, -1], ["", 0, 0]]
                        Pill {
                            required property var modelData
                            width: 24; height: 22; size: 9
                            text: modelData[0]; opacity: text ? 1 : 0; enabled: text !== ""
                            onClicked: text === "●" ? cs.setNudge(null) : cs.nudge(modelData[1], modelData[2])
                        }
                    }
                }
            }
        }

        SectionLabel { text: "Colors" }
        RowLayout {
            Layout.topMargin: -8
            spacing: 8
            Repeater {
                model: [["hours", "Hours"], ["sep", "Sep"], ["minutes", "Minutes"], ["seconds", "Seconds"]]
                Column {
                    required property var modelData
                    spacing: 3
                    Pill {
                        anchors.horizontalCenter: parent.horizontalCenter
                        width: 34; height: 24; rgb: cs.rgbOf(modelData[0])
                        onClicked: picker.openFor(modelData[1], rgb, (c) => cs.edit({ "colors": { [modelData[0]]: c } }))
                    }
                    Text { anchors.horizontalCenter: parent.horizontalCenter; text: modelData[1]; color: Theme.dim; font.pixelSize: 10 }
                }
            }
        }

        Choice { key: "sep"; label: "Separator"; options: ["solid", "blink", "throb"] }
        Choice { key: "seconds"; label: "Seconds"; options: ["off", "below", "dot", "bar"] }
        Choice { key: "blocking"; label: "Background"; options: ["none", "box", "shadow"] }
        BrightnessSlider {
            visible: cs.get("blocking") !== "none"
            Layout.fillWidth: true; Layout.topMargin: -6
            label: "Opacity"; syncKey: "clock:opacity:" + cs.target; value: Number(cs.get("opacity")) / 100
            onCommitted: (val) => cs.edit({ "opacity": Math.round(val * 100) })
        }
        Choice { key: "format"; label: "Time format"; options: [{ "value": "12h", "label": "12 h" }, { "value": "24h", "label": "24 h" }] }
    }

    ColorPickerPopup { id: picker }
}
