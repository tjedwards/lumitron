import QtQuick

// The one clickable shape: tabs, segmented options, small actions, stepper and nudge keys,
// and (with rgb) a color swatch.
Rectangle {
    id: pill
    property string text: ""
    property bool selected: false
    property bool flat: false             // no fill or border until hovered / selected
    property var rgb: null                // [r, g, b]: a swatch of that color
    property int size: 12                 // font pixel size
    signal clicked()

    implicitWidth: rgb ? 22 : lbl.implicitWidth + 2 * size
    implicitHeight: rgb ? 22 : size + 14
    radius: 6
    opacity: enabled || (parent && !parent.enabled) ? 1 : 0.4     // a disabled container dims itself
    color: rgb ? Theme.rgb(rgb)
         : selected ? Theme.accentFill
         : ma.containsMouse ? Theme.hover
         : flat ? "transparent" : Theme.fill
    border.width: rgb && (selected || ma.containsMouse) ? 2 : 1
    border.color: rgb ? (selected || ma.containsMouse ? "#FFFFFF" : "#44FFFFFF")
                : selected ? Theme.accentLine
                : flat ? "transparent" : Theme.line
    Behavior on color { ColorAnimation { duration: 110 } }

    Text {
        id: lbl
        anchors.centerIn: parent
        text: pill.text
        color: pill.selected ? Theme.accentText : pill.flat ? Theme.dim : Theme.text
        font { pixelSize: pill.size; weight: pill.selected ? Font.DemiBold : Font.Medium }
    }
    MouseArea { id: ma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: pill.clicked() }
}
