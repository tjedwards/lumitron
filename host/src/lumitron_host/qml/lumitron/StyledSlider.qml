import QtQuick
import QtQuick.Controls

// The dark slider: thin track, tinted fill, round handle, optional reference tick (0..1).
Slider {
    id: s
    property color tint: Theme.accent
    property real tick: -1
    property bool tickStrong: false

    implicitHeight: 22
    background: Item {
        x: s.leftPadding; y: s.topPadding + (s.availableHeight - height) / 2
        implicitWidth: 160; width: s.availableWidth; height: 12
        Rectangle {
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width; height: 4; radius: 2
            color: "#22FFFFFF"
            Rectangle { width: s.visualPosition * parent.width; height: 4; radius: 2; color: s.tint }
        }
        Rectangle {
            visible: s.tick >= 0
            x: Math.round(Math.min(1, s.tick) * (parent.width - width))
            width: 2; height: 12; radius: 1
            color: s.tickStrong ? "#D0FFFFFF" : "#66FFFFFF"
        }
    }
    handle: Rectangle {
        x: s.leftPadding + s.visualPosition * (s.availableWidth - width)
        y: s.topPadding + (s.availableHeight - height) / 2
        implicitWidth: 14; implicitHeight: 14; radius: 7
        color: s.pressed ? "#BAE6FD" : Theme.strong
        border { color: s.tint; width: 2 }
    }
}
