import QtQuick
import QtQuick.Controls

// Corner HUD tooltip that never covers the button it explains. The HUD window is only as big as its card, and a
// plain attached ToolTip is kept inside its window, so it landed on the icons. This one is its own window
// (Popup.Window, Qt 6.8+; older Qt falls back to an in-window popup) opened on the side away from the screen edge:
// above the target for a bottom corner, below it for a top corner.
//   HudTip { target: someButton; shown: someArea.containsMouse; text: "..."; below: win.cornerTop }
ToolTip {
    id: tip
    property Item target
    property bool shown: false
    property bool below: false

    parent: target
    visible: shown && text.length > 0
    delay: 400
    popupType: Popup.Window
    margins: 0
    x: Math.round(((target ? target.width : 0) - width) / 2)
    y: below ? (target ? target.height : 0) + 6 : -height - 6

    contentItem: Text {
        text: tip.text
        color: "#E5E7EB"
        font.pixelSize: 11
        lineHeight: 1.2
    }
    background: Rectangle {
        color: "#F01C1F26"
        border.color: "#33FFFFFF"
        border.width: 1
        radius: 6
    }
}
