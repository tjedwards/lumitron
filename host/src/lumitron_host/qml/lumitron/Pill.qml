import QtQuick
import QtQuick.Controls

// The one clickable shape: tabs, segmented options, small actions, stepper and nudge keys,
// and (with rgb) a color swatch.
Rectangle {
    id: pill
    property string text: ""
    property bool selected: false
    property bool flat: false             // no fill or border until hovered / selected
    property var rgb: null                // [r, g, b]: a swatch of that color
    property bool crossedOut: false       // swatch with no color / disabled (diagonal slash)
    property int size: 12                 // font pixel size
    property string tip: ""               // optional hover tooltip
    readonly property bool isSwatch: rgb !== null || crossedOut
    signal clicked()

    implicitWidth: isSwatch ? 22 : lbl.implicitWidth + 2 * size
    implicitHeight: isSwatch ? 22 : size + 14
    radius: 6
    opacity: enabled || (parent && !parent.enabled) ? 1 : 0.4     // a disabled container dims itself
    color: rgb ? Theme.rgb(rgb)
         : crossedOut ? (ma.containsMouse ? Theme.hover : Theme.fill)
         : selected ? Theme.accentFill
         : ma.containsMouse ? Theme.hover
         : flat ? "transparent" : Theme.fill
    border.width: isSwatch && (selected || ma.containsMouse) ? 2 : 1
    border.color: isSwatch ? (selected || ma.containsMouse ? "#FFFFFF" : "#44FFFFFF")
                : selected ? Theme.accentLine
                : flat ? "transparent" : Theme.line
    Behavior on color { ColorAnimation { duration: 110 } }

    Item {
        visible: pill.crossedOut
        anchors { fill: parent; margins: 2 }
        clip: true
        Rectangle {
            anchors.centerIn: parent
            width: Math.sqrt(parent.width * parent.width + parent.height * parent.height)
            height: 1.5
            rotation: -Math.atan2(parent.height, parent.width) * 180 / Math.PI
            color: Theme.err
            antialiasing: true
        }
    }

    Text {
        id: lbl
        anchors.centerIn: parent
        text: pill.text
        color: pill.selected ? Theme.accentText : pill.flat ? Theme.dim : Theme.text
        font { pixelSize: pill.size; weight: pill.selected ? Font.DemiBold : Font.Medium }
    }
    MouseArea { id: ma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: pill.clicked() }
    ToolTip {
        id: pillTip
        visible: pill.tip !== "" && ma.containsMouse
        delay: 350
        text: pill.tip
        contentItem: Text {
            text: pillTip.text
            color: "#E5E7EB"
            font.pixelSize: 11
            wrapMode: Text.WordWrap
            width: Math.min(implicitWidth, 240)
        }
        background: Rectangle {
            color: "#F01C1F26"
            border.color: "#33FFFFFF"
            border.width: 1
            radius: 6
        }
    }
}
