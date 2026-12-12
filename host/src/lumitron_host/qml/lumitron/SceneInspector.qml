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
    readonly property string screenState: Store.screenState
    function has(key) { return sceneOverride[key] !== null && sceneOverride[key] !== undefined; }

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
                }
            }
        }
        Rectangle { Layout.fillWidth: true; height: 1; color: "#14FFFFFF" }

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

        Repeater {       // per-scene brightness / HDR, relative to the global level (panel: scene x global)
            model: [{ "key": "brightness", "label": "Brightness" }, { "key": "hdr", "label": "HDR" }]
            BrightnessSlider {
                required property var modelData
                readonly property string key: modelData.key
                visible: !insp.isOverlay && (key === "brightness" || insp.entry.hdr === true)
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
            visible: !insp.isOverlay && Store.sceneClock(insp.entry.name) !== null
            Layout.fillWidth: true; spacing: 8
            Text { text: "Clock"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } }
            Text { text: "own options"; color: "#FFAA5A"; Layout.fillWidth: true; font.pixelSize: 11 }
            Pill {
                text: "Use global"; size: 10; implicitHeight: 18; selected: true
                enabled: Store.editable
                onClicked: Store.setOverride(insp.entry.name, "clock", null)
            }
        }
        Hint { visible: !insp.isOverlay; text: "Relative to the global brightness in Settings: 100 % follows it, lower dims this scene further. Changes save automatically." }
        Item { visible: !insp.isOverlay; Layout.fillHeight: true }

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
