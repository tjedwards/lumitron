import QtQuick

// Small pill badge ("live", "HDR", "Active"); solid = filled with the tint.
Rectangle {
    id: badge
    property string text: ""
    property color tint: Theme.accent
    property bool solid: false
    radius: 5
    implicitWidth: lbl.implicitWidth + 10
    implicitHeight: lbl.implicitHeight + 4
    color: solid ? tint : Qt.rgba(tint.r, tint.g, tint.b, 0.16)
    border.color: Qt.rgba(tint.r, tint.g, tint.b, solid ? 1 : 0.45)
    Text {
        id: lbl
        anchors.centerIn: parent
        text: badge.text
        color: badge.solid ? "#0B1120" : Qt.lighter(badge.tint, 1.35)
        font { pixelSize: 10; weight: Font.DemiBold }
    }
}
