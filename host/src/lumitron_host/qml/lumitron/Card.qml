import QtQuick
import QtQuick.Layouts

// A rounded panel with an optional section title; children stack in a column.
Rectangle {
    id: card
    property string title: ""
    property alias spacing: col.spacing
    default property alias content: col.data

    implicitHeight: col.implicitHeight + 32
    radius: 12
    color: Theme.card
    border.color: Theme.line
    Behavior on border.color { ColorAnimation { duration: 150 } }

    ColumnLayout {
        id: col
        anchors { fill: parent; margins: 16 }
        spacing: 12
        SectionLabel { visible: card.title !== ""; text: card.title }
    }
}
