import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

// Recent mirror captures, Save on click / Keep N, Save / Sendable PNG export, and Load from disk.
ColumnLayout {
    id: root
    spacing: 10

    property var pickedItem: null
    property string saveStyle: "plain10x"
    property bool saveSurprise: false
    property string saveNote: ""

    function openItemMenu(item) {
        pickedItem = item;
        saveStyle = "plain10x";
        saveSurprise = false;
        saveNote = "";
        itemPopup.open();
    }

    function openSaveDialog(style, surprise) {
        saveStyle = style;
        saveSurprise = Boolean(surprise);
        if (Store.defaultSaveUrl !== "") saveDialog.currentFolder = Store.defaultSaveUrl;
        itemPopup.close();
        saveDialog.open();
    }

    FileDialog {
        id: loadDialog
        title: "Load a Lumitron image"
        fileMode: FileDialog.OpenFile
        nameFilters: ["PNG images (*.png)"]
        onAccepted: {
            if (selectedFile) Store.openImagePath(selectedFile);
        }
    }

    FileDialog {
        id: saveDialog
        title: root.saveStyle === "sendable" ? "Save sendable Lumitron PNG" : "Save PNG"
        fileMode: FileDialog.SaveFile
        nameFilters: ["PNG images (*.png)"]
        onAccepted: {
            if (!root.pickedItem || !selectedFile) return;
            var dest = String(selectedFile);
            if (!dest.toLowerCase().endsWith(".png")) dest += ".png";
            Store.saveRecent(root.pickedItem.id, dest, root.saveStyle, root.saveSurprise, function(ok) {
                if (ok) root.saveNote = "Saved.";
            });
        }
    }

    Rectangle { Layout.fillWidth: true; height: 1; color: "#14FFFFFF" }

    ToggleSwitch {
        Layout.fillWidth: true
        enabled: Store.apiUp
        text: "Save on click"
        checked: Store.saveOnClick
        onToggled: (next) => Store.setScreenConfig({ "save_on_click": next })
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 8
        Text { text: "Keep"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } }
        SegmentedChoice {
            Layout.fillWidth: true; implicitHeight: 24
            enabled: Store.apiUp
            options: ["1", "2", "3", "4", "5"]
            current: String(Store.recentKeep)
            onPicked: (v) => Store.setScreenConfig({ "recent_keep": Number(v) })
        }
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 6
        Pill {
            Layout.fillWidth: true
            text: "Save now"; size: 11; implicitHeight: 26
            enabled: Store.apiUp && Store.canGrab
            onClicked: Store.grabRecent()
        }
        Pill {
            Layout.fillWidth: true
            text: Store.imageBusy ? "Loading…" : "Load from disk…"
            size: 11; implicitHeight: 26
            enabled: Store.apiUp && !Store.imageBusy
            onClicked: {
                if (Store.defaultSaveUrl !== "") loadDialog.currentFolder = Store.defaultSaveUrl;
                loadDialog.open();
            }
        }
    }

    SectionLabel { text: "Recent captures" }

    Hint {
        visible: Store.recentItems.length === 0
        text: "No recent captures yet. Turn on Save on click, click Save now, or drop a PNG onto this window."
    }

    Flow {
        visible: Store.recentItems.length > 0
        Layout.fillWidth: true
        spacing: 6
        Repeater {
            model: Store.recentItems
            Rectangle {
                id: thumbBox
                required property var modelData
                readonly property var item: modelData
                readonly property bool isUnrevealed: item.revealed === false
                width: 42; height: 64; radius: 6
                color: "#090B10"
                border.color: ma.containsMouse ? Theme.accentLine : (isUnrevealed ? "#88F59E0B" : Theme.line)
                clip: true

                Image {
                    anchors { fill: parent; margins: 2 }
                    cache: false
                    smooth: false
                    fillMode: Image.PreserveAspectFit
                    source: (!thumbBox.isUnrevealed && thumbBox.item.url)
                            ? thumbBox.item.url
                            : "../../lumitron_assets/gift.png"
                }

                Rectangle {
                    visible: thumbBox.isUnrevealed
                    anchors { right: parent.right; top: parent.top; margins: 3 }
                    width: 8; height: 8; radius: 4
                    color: Theme.warn
                    border.color: "#090B10"; border.width: 1
                }

                MouseArea {
                    id: ma
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.openItemMenu(thumbBox.item)
                }
            }
        }
    }

    Hint {
        visible: root.saveNote !== ""
        text: root.saveNote
        color: Theme.ok
    }

    Popup {
        id: itemPopup
        parent: Overlay.overlay
        modal: true; focus: true; padding: 14
        anchors.centerIn: parent
        width: 280
        background: Rectangle { radius: 12; color: Theme.card; border.color: Theme.line }
        contentItem: ColumnLayout {
            spacing: 10
            readonly property var it: root.pickedItem || ({})
            readonly property bool unrevealed: it.revealed === false

            RowLayout {
                spacing: 10
                Rectangle {
                    width: 38; height: 56; radius: 6; color: "#090B10"; border.color: Theme.line; clip: true
                    Image {
                        anchors { fill: parent; margins: 2 }
                        cache: false; smooth: false; fillMode: Image.PreserveAspectFit
                        source: (!itemPopup.contentItem.unrevealed && itemPopup.contentItem.it.url)
                                ? itemPopup.contentItem.it.url
                                : "../../lumitron_assets/gift.png"
                    }
                }
                ColumnLayout {
                    spacing: 3
                    Text {
                        text: itemPopup.contentItem.unrevealed ? "Surprise gift" : "Recent capture"
                        color: Theme.strong; font { pixelSize: 13; weight: Font.DemiBold }
                    }
                    Text {
                        text: (itemPopup.contentItem.it.w || "?") + "×" + (itemPopup.contentItem.it.h || "?")
                        color: Theme.dim; font.pixelSize: 11
                    }
                }
            }

            Pill {
                Layout.fillWidth: true
                text: "Show on panel"; size: 12; implicitHeight: 28; selected: true
                enabled: Store.apiUp && !Store.imageBusy && Boolean(itemPopup.contentItem.it.id)
                onClicked: {
                    var id = itemPopup.contentItem.it.id;
                    itemPopup.close();
                    Store.openRecent(id);
                }
            }

            Rectangle { Layout.fillWidth: true; height: 1; color: "#14FFFFFF" }

            ColumnLayout {
                visible: !itemPopup.contentItem.unrevealed
                Layout.fillWidth: true
                spacing: 8

                RowLayout {
                    Layout.fillWidth: true; spacing: 6
                    Pill {
                        Layout.fillWidth: true; text: "Save 1× PNG…"; size: 11; implicitHeight: 26
                        onClicked: root.openSaveDialog("plain1x", false)
                    }
                    Pill {
                        Layout.fillWidth: true; text: "Save ×10 PNG…"; size: 11; implicitHeight: 26
                        onClicked: root.openSaveDialog("plain10x", false)
                    }
                }

                ToggleSwitch {
                    id: surpriseToggle
                    Layout.fillWidth: true
                    text: "Surprise (wrap as gift)"
                    checked: root.saveSurprise
                    onToggled: (next) => root.saveSurprise = next
                }

                Pill {
                    Layout.fillWidth: true
                    text: "Sendable PNG…"; size: 11; implicitHeight: 26; selected: true
                    onClicked: root.openSaveDialog("sendable", root.saveSurprise)
                }
            }

            Hint {
                visible: itemPopup.contentItem.unrevealed
                text: "Show this surprise on your panel first to reveal it here."
            }

            RowLayout {
                Layout.fillWidth: true; spacing: 6
                Pill {
                    Layout.fillWidth: true; text: "Remove"; size: 11; implicitHeight: 24; flat: true
                    onClicked: {
                        var id = itemPopup.contentItem.it.id;
                        itemPopup.close();
                        if (id) Store.removeRecent(id);
                    }
                }
                Pill {
                    Layout.fillWidth: true; text: "Close"; size: 11; implicitHeight: 24; flat: true
                    onClicked: itemPopup.close()
                }
            }
        }
    }
}
