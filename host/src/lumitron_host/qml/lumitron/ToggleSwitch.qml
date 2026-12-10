import QtQuick
import QtQuick.Layouts

// "Label ........ (o )" row; toggled(next) asks for the new state, `checked` shows the current one.
RowLayout {
    id: sw
    property string text: ""
    property bool checked: false
    signal toggled(bool checked)

    spacing: 10; opacity: enabled ? 1 : 0.45
    Text { text: sw.text; color: Theme.text; Layout.fillWidth: true; font { pixelSize: 12; weight: Font.Medium } }
    Pill {
        implicitWidth: 36; implicitHeight: 20; radius: 10
        selected: sw.checked
        onClicked: sw.toggled(!sw.checked)
        Rectangle {
            width: 14; height: 14; radius: 7; y: 3
            x: sw.checked ? parent.width - width - 3 : 3
            color: sw.checked ? Theme.accentText : Theme.dim
            Behavior on x { NumberAnimation { duration: 120; easing.type: Easing.OutCubic } }
        }
    }
}
