import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Settings tab: global brightness & HDR, orientation (live preview on the panel), status LED
// (level, solid base colors, pulsing alerts with a flash count) and lock / idle.
// Defaults are those of lumitron_config.DEFAULT_SETTINGS.
ScrollView {
    id: root
    property bool tabActive: false
    readonly property bool invertX: Store.setting("orientation.invert_x", false) === true
    readonly property bool invertY: Store.setting("orientation.invert_y", false) === true

    // Orientation preview: on while the card is hovered or pinned, renewed every 10 s,
    // paused while the window is hidden, ended when the tab is left or the window closes.
    property bool pinned: false
    property bool previewSent: false
    readonly property bool previewWanted: tabActive && Store.active && (hover.hovered || pinned)
    function sendPreview(show, ix, iy) {
        if (!show && !previewSent) return;
        previewSent = show;
        if (show) renew.restart(); else renew.stop();
        Store.preview(show, ix === undefined ? invertX : ix, iy === undefined ? invertY : iy);
    }
    function stopPreview() { pinned = false; sendPreview(false); }
    onPreviewWantedChanged: sendPreview(previewWanted)
    onTabActiveChanged: if (!tabActive) stopPreview()
    Component.onDestruction: sendPreview(false)
    Timer { id: renew; interval: 10000; repeat: true; onTriggered: root.sendPreview(true) }

    component Level: BrightnessSlider {
        property string path; property real dflt
        Layout.fillWidth: true
        value: Number(Store.setting(path, dflt))
        enabled: Store.editable
        onCommitted: (v) => Store.putSetting(path, v)
    }
    component LedRow: RowLayout {        // defN 0: a solid base state, else a pulse with a flash count
        id: led
        property string key; property string label; property var defColor; property int defN: 0
        readonly property string path: "status_led.states." + key
        readonly property var color: Store.setting(path + ".color", defColor)
        readonly property var rgb: Array.isArray(color) && color.length === 3 ? color : defColor
        readonly property real setN: Number(Store.setting(path + ".n", defN))
        readonly property int n: setN >= 1 && setN <= 9 ? Math.round(setN) : defN
        Layout.fillWidth: true
        enabled: Store.editable
        spacing: 10
        Pill { rgb: led.rgb; onClicked: picker.openFor(led.label, led.rgb, (c) => Store.putSetting(led.path + ".color", c)) }
        Text { text: led.label; color: Theme.text; font.pixelSize: 12; Layout.fillWidth: true }
        Text { visible: led.defN === 0; text: "Solid"; color: Theme.faint; font.pixelSize: 11 }
        Pill {
            visible: led.defN > 0; text: "−"; implicitWidth: 22; implicitHeight: 22; enabled: led.n > 1
            onClicked: Store.putSetting(led.path + ".n", led.n - 1)
        }
        Text {
            visible: led.defN > 0; text: led.n + "×"; color: Theme.strong; horizontalAlignment: Text.AlignHCenter
            Layout.preferredWidth: 24; font { pixelSize: 12; weight: Font.DemiBold }
        }
        Pill {
            visible: led.defN > 0; text: "+"; implicitWidth: 22; implicitHeight: 22; enabled: led.n < 9
            onClicked: Store.putSetting(led.path + ".n", led.n + 1)
        }
    }
    component Divider: Rectangle { Layout.fillWidth: true; height: 1; color: "#12FFFFFF" }
    component Caption: Text { color: Theme.dim; font { pixelSize: 11; weight: Font.Medium } }

    contentWidth: availableWidth
    topPadding: 16; bottomPadding: 16
    clip: true

    ColumnLayout {
        x: Math.max(16, (root.availableWidth - width) / 2)
        width: Math.min(root.availableWidth - 32, 680)
        spacing: 14

        Card {
            title: "Global Brightness"
            Layout.fillWidth: true
            spacing: 14
            Level { label: "Brightness"; path: "brightness.standard"; dflt: 1.0 }
            Level { label: "HDR"; path: "brightness.hdr"; dflt: 1.0 }
            Hint { text: "Baseline levels for all scenes. Per-scene overrides can be adjusted in the Scenes tab." }
        }

        Card {
            Layout.fillWidth: true
            border.color: root.previewWanted ? "#6638BDF8" : Theme.line
            HoverHandler { id: hover }
            RowLayout {
                spacing: 8
                SectionLabel { text: "Orientation"; Layout.fillWidth: true }
                Badge { visible: root.previewWanted || Store.obj(Store.st.orientation_preview).active === true; text: "Previewing" }
                Pill {
                    text: root.pinned ? "Stop preview" : "Preview"; size: 10; implicitHeight: 22; selected: root.pinned
                    onClicked: root.pinned = !root.pinned
                }
            }
            RowLayout {
                spacing: 24
                enabled: Store.editable
                ToggleSwitch {
                    Layout.fillWidth: true; text: "Invert X"; checked: root.invertX
                    onToggled: (next) => { Store.putSetting("orientation.invert_x", next); root.sendPreview(true, next, root.invertY); }
                }
                ToggleSwitch {
                    Layout.fillWidth: true; text: "Invert Y"; checked: root.invertY
                    onToggled: (next) => { Store.putSetting("orientation.invert_y", next); root.sendPreview(true, root.invertX, next); }
                }
            }
            Hint { text: "Hover or toggle here to display T / B / L / R orientation markers live on the panel." }
        }

        Card {
            title: "Status LED"
            Layout.fillWidth: true
            Level { label: "LED level"; path: "status_led.level"; dflt: 0.1 }
            Divider {}
            Caption { text: "Base states (always solid)" }
            ColumnLayout {
                spacing: 6
                LedRow { key: "error"; label: "Error"; defColor: [255, 0, 0] }
                LedRow { key: "ok_pc"; label: "PC connected"; defColor: [0, 255, 220] }
                LedRow { key: "ok"; label: "Standalone OK"; defColor: [0, 255, 0] }
            }
            Divider {}
            Caption { text: "Intermittent alerts (flashes over base)" }
            ColumnLayout {
                spacing: 6
                LedRow { key: "wifi"; label: "No Wi-Fi"; defColor: [255, 96, 0]; defN: 2 }
                LedRow { key: "time"; label: "No valid time"; defColor: [255, 220, 0]; defN: 1 }
                LedRow { key: "usb"; label: "USB power"; defColor: [255, 150, 0]; defN: 3 }
                LedRow { key: "boot"; label: "Booting"; defColor: [255, 255, 255]; defN: 1 }
            }
        }

        Card {
            title: "When the PC is locked or idle"
            Layout.fillWidth: true
            SegmentedChoice {
                Layout.fillWidth: true; options: [{ "value": "nothing", "label": "Do nothing" }, "dim", "blank"]
                enabled: Store.editable; current: Store.setting("lock_idle.action", "") || "nothing"
                onPicked: (v) => Store.putSetting("lock_idle.action", v)
            }
            Level { visible: Store.setting("lock_idle.action", "") === "dim"; label: "Dim to"; path: "lock_idle.level"; dflt: 0.2 }
            Hint { text: "Applied while your PC is locked or away; the panel returns to your selection automatically." }
        }

        Card {
            title: "Panel setup"
            Layout.fillWidth: true
            Hint { text: "New panel, new Wi-Fi network or a new PC? Plug the panel in over USB to set its Wi-Fi and timezone and pair it with this PC." }
            Pill { text: "Set up panel over USB…"; enabled: Store.apiUp; onClicked: setup.openSetup() }
        }
    }

    ColorPickerPopup { id: picker }
    PanelSetup { id: setup }
}
