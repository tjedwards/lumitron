import QtQuick
import QtQuick.Layouts

// 0-100 % slider. With a globalValue (>= 0) it shows the level used without an override as a tick
// (100 % for per-scene sliders, which are relative to the global level), plus a "Use global" pill
// while overridden. Commits on release, or 160 ms after keyboard/wheel steps.
ColumnLayout {
    id: root
    property string label: ""
    property string syncKey: ""           // a new key drops a half-made edit
    property real value: 0.8
    property real globalValue: -1
    property bool isOverride: false
    signal committed(real val)
    signal resetToGlobal()

    property real local: value
    property bool dirty: false
    onSyncKeyChanged: { debounce.stop(); dirty = false; local = value; }
    onValueChanged: if (!slider.pressed && !dirty) local = value
    function commit() { debounce.stop(); dirty = false; committed(Math.round(Math.max(0, Math.min(1, local)) * 100) / 100); }
    Timer { id: debounce; interval: 160; onTriggered: root.commit() }

    spacing: 4
    opacity: enabled ? 1 : 0.45
    RowLayout {
        spacing: 8
        Text { text: root.label; color: Theme.text; Layout.fillWidth: true; font { pixelSize: 12; weight: Font.Medium } }
        Pill {
            visible: root.globalValue >= 0 && root.isOverride
            text: "Use global"; size: 10; implicitHeight: 18; selected: true
            onClicked: { debounce.stop(); root.dirty = false; root.local = root.globalValue; root.resetToGlobal(); }
        }
        Text { visible: root.globalValue >= 0 && !root.isOverride; text: "global"; color: Theme.faint; font.pixelSize: 10 }
        Text {
            text: Math.round(root.local * 100) + "%"
            color: Theme.strong
            horizontalAlignment: Text.AlignRight
            Layout.preferredWidth: 34
            font { pixelSize: 12; weight: Font.DemiBold }
        }
    }
    StyledSlider {
        id: slider
        Layout.fillWidth: true
        stepSize: 0.01
        value: root.local
        tick: root.globalValue
        tickStrong: root.isOverride
        onMoved: { root.local = value; root.dirty = true; if (!pressed) debounce.restart(); }
        onPressedChanged: if (!pressed && root.dirty) root.commit()
    }
}
