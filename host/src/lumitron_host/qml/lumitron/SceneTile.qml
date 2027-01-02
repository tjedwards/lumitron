import QtQuick
import QtQuick.Layouts

// Grid tile for a scene (or the clock overlay): thumbnail, title, active ring and dot,
// "live" / "on" badge, a clock mark when the scene has its own clock options, and a
// "Switching…" label with a running bar while the panel switches.
Rectangle {
    id: tile
    property var item: ({})               // { name, title, thumb, color, kind, isOverlay, orientations }
    property bool active: false           // the panel shows it (or the overlay is on)
    property bool inspected: false
    property bool switching: false
    property bool ownClock: false         // the scene has its own clock options
    property bool supportsPortrait: true
    property bool supportsLandscape: true
    property bool incompatible: false
    readonly property bool supportsBoth: supportsPortrait && supportsLandscape
    readonly property bool landscapeOnly: supportsLandscape && !supportsPortrait
    signal clicked()

    implicitWidth: 112
    implicitHeight: 148
    radius: 10
    clip: true
    opacity: incompatible ? 0.45 : 1.0
    color: active ? (ma.containsMouse ? "#2438BDF8" : "#1838BDF8")
         : inspected ? "#1E2534" : (ma.containsMouse && !incompatible) ? "#1B212E" : Theme.card
    border.width: active ? 2 : inspected ? 1.5 : 1
    border.color: active ? Theme.accent : switching ? "#BF38BDF8"
                : inspected ? "#7038BDF8" : (ma.containsMouse && !incompatible) ? "#2EFFFFFF" : "#16FFFFFF"
    Behavior on color { ColorAnimation { duration: 110 } }

    ColumnLayout {
        anchors { fill: parent; margins: 9 }
        spacing: 7
        Item {
            Layout.alignment: Qt.AlignHCenter
            implicitWidth: 93
            implicitHeight: 93
            // Landscape shadow frame behind the portrait thumbnail when a scene supports both orientations
            Rectangle {
                visible: tile.supportsBoth
                anchors.centerIn: parent
                width: 93; height: 63; radius: 3
                color: tile.active ? "#1A38BDF8" : "#1C000000"
                border.width: 1
                border.color: tile.active ? "#5538BDF8" : "#26FFFFFF"
            }
            SceneThumb {
                anchors.centerIn: parent
                landscapeOnly: tile.landscapeOnly
                name: tile.item.name || ""; title: tile.item.title || ""; source: tile.item.thumb || ""; tint: tile.item.color || ""
            }
        }
        Row {
            Layout.alignment: Qt.AlignHCenter
            spacing: 4
            Rectangle {
                visible: tile.active && !tile.switching
                anchors.verticalCenter: parent.verticalCenter; width: 6; height: 6; radius: 3; color: Theme.accent
            }
            Text {
                width: Math.min(implicitWidth, tile.width - 28)
                text: tile.item.title || tile.item.name || ""
                color: tile.active ? Theme.strong : Theme.text
                elide: Text.ElideRight
                font { pixelSize: 12; weight: tile.active ? Font.DemiBold : Font.Medium }
            }
        }
        Text {
            visible: tile.switching; Layout.alignment: Qt.AlignHCenter; Layout.topMargin: -4
            text: "Switching…"; color: Theme.accentText; font { pixelSize: 10; weight: Font.Medium }
        }
        Item { Layout.fillHeight: true }
    }

    Rectangle {      // dark backing keeps the badge crisp over bright thumbnails
        visible: tile.item.name === "screen" || tile.item.name === "mouse" || (tile.item.isOverlay === true && tile.active)
        anchors { top: parent.top; right: parent.right; margins: 6 }
        width: badge.width; height: badge.height; radius: 5
        color: "#E6111622"
        Badge { id: badge; text: tile.item.isOverlay ? "on" : "live"; solid: tile.item.isOverlay === true }
    }

    Rectangle {      // own clock options: a small clock face, top-left (badges sit top-right)
        visible: tile.ownClock
        anchors { top: parent.top; left: parent.left; margins: 6 }
        width: 18; height: 18; radius: 5
        color: "#E6111622"
        Rectangle {
            anchors.centerIn: parent
            width: 12; height: 12; radius: 6
            color: "transparent"; border { color: "#FFAA5A"; width: 1.5 }
            Rectangle { x: 5.25; y: 2.5; width: 1.5; height: 4; radius: 0.75; color: "#FFAA5A" }   // hour hand
            Rectangle { x: 5.25; y: 5.25; width: 3.5; height: 1.5; radius: 0.75; color: "#FFAA5A" } // minute hand
        }
    }

    Rectangle {      // indeterminate progress along the bottom edge
        visible: tile.switching
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        height: 3
        color: "#1F38BDF8"
        Rectangle {
            id: bar
            width: parent.width * 0.42; height: 3; radius: 1.5
            color: Theme.accent
            NumberAnimation on x {
                running: tile.switching; loops: Animation.Infinite
                from: -bar.width; to: tile.width; duration: 950; easing.type: Easing.InOutQuad
            }
        }
    }
    MouseArea { id: ma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: tile.clicked() }
}
