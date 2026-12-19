import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// "Update on USB power": the panel refuses to update without its main (Molex) power, because the PC could go to
// sleep or shut down mid-install. The user is at the PC and clicking, so offer the override with a warning.
Popup {
    id: pop
    parent: Overlay.overlay
    modal: true; focus: true; padding: 16
    width: 400
    x: parent ? Math.round((parent.width - width) / 2) : 0
    y: parent ? Math.round((parent.height - height) / 3) : 0
    background: Rectangle { radius: 12; color: Theme.card; border.color: Theme.line }
    contentItem: ColumnLayout {
        spacing: 10
        SectionLabel { text: "The panel's main power isn't connected" }
        Text {
            Layout.fillWidth: true; wrapMode: Text.WordWrap
            color: Theme.text; font.pixelSize: 12; lineHeight: 1.3
            text: "The panel only updates on its main power: the Molex cable from the PC's power supply. "
                  + "Right now it runs on USB power alone, so it won't update by itself."
        }
        Hint {
            text: "Best: shut the PC down, plug in the panel's Molex power cable, and the update installs on its own. "
                  + "Or update on USB power now."
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.WordWrap
            color: Theme.warn; font.pixelSize: 12; lineHeight: 1.3
            text: "On USB power, keep the PC on and awake until the panel lights up again (a few minutes): don't "
                  + "shut it down, restart it or let it sleep. If the power goes mid-update, the panel keeps "
                  + "running its current version."
        }
        Flow {
            Layout.fillWidth: true; spacing: 6
            Pill {
                text: "Update on USB power"; size: 11; implicitHeight: 24; selected: true
                onClicked: { pop.close(); Store.installUpdate(true); }
            }
            Pill { text: "Cancel"; size: 11; implicitHeight: 24; flat: true; onClicked: pop.close() }
        }
    }
}
