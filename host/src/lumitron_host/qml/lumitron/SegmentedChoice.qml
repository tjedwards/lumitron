import QtQuick

// One row of options, one selected. An option is a value ("stack": shown as "Stack") or
// { "value": "12h", "label": "12 h" }. Stretched, the options share the width equally.
Rectangle {
    id: seg
    property var options: []
    property string current: ""
    property bool stretch: true
    signal picked(string value)

    implicitWidth: stretch ? 0 : row.implicitWidth + 4
    implicitHeight: 30
    radius: 8
    color: "#0C0F16"
    border.color: Theme.line
    opacity: enabled ? 1 : 0.45
    Row {
        id: row
        anchors { fill: parent; margins: 2 }
        spacing: 2
        Repeater {
            model: seg.options
            Pill {
                required property var modelData
                readonly property string value: modelData.value || modelData
                width: seg.stretch ? (row.width - (seg.options.length - 1) * 2) / Math.max(1, seg.options.length) : implicitWidth
                height: row.height
                flat: true
                text: modelData.label || value.charAt(0).toUpperCase() + value.slice(1)
                tip: modelData.tip || ""
                selected: value === seg.current
                onClicked: seg.picked(value)
            }
        }
    }
}
