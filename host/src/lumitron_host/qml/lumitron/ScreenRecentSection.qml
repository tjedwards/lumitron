import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

// Recent mirror captures, Save on click / Keep 0..5, export format & gift selector,
// right-click context menu (Copy / Save / Delete), and Load from disk.
ColumnLayout {
    id: root
    spacing: 10

    property var pickedItem: null
    property string exportStyle: "sendable"      // "plain1x" | "plain10x" | "sendable"
    property bool exportSurprise: false          // only applies when exportStyle === "sendable"
    property string actionNote: ""

    function showNote(msg) {
        actionNote = msg;
        noteTimer.restart();
    }

    function openItemMenu(item) {
        pickedItem = item;
        itemPopup.open();
    }

    function saveItem(item) {
        if (!item || item.revealed === false) return;
        pickedItem = item;
        if (Store.defaultSaveUrl !== "") saveDialog.currentFolder = Store.defaultSaveUrl;
        itemPopup.close();
        saveDialog.open();
    }

    function copyItem(item) {
        if (!item || item.revealed === false) return;
        var surprise = root.exportStyle === "sendable" && root.exportSurprise;
        Store.copyRecent(item.id, root.exportStyle, surprise, function(ok) {
            if (ok) root.showNote("Copied to clipboard.");
        });
    }

    Timer {
        id: noteTimer
        interval: 3000
        onTriggered: root.actionNote = ""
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
        title: root.exportStyle === "sendable" ? "Save sendable Lumitron PNG" : "Save PNG"
        fileMode: FileDialog.SaveFile
        nameFilters: ["PNG images (*.png)"]
        onAccepted: {
            if (!root.pickedItem || !selectedFile) return;
            var dest = String(selectedFile);
            if (!dest.toLowerCase().endsWith(".png")) dest += ".png";
            var surprise = root.exportStyle === "sendable" && root.exportSurprise;
            Store.saveRecent(root.pickedItem.id, dest, root.exportStyle, surprise, function(ok) {
                if (ok) root.showNote("Saved.");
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
        id: keepRow
        Layout.fillWidth: true
        spacing: 8
        HoverHandler { id: keepHover }
        ToolTip {
            id: keepTip
            visible: keepHover.hovered
            delay: 350
            text: "Target number of recent captures to keep automatically (0 pauses auto-saving). Lowering this never deletes captures you already have."
            contentItem: Text {
                text: keepTip.text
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
        Text { text: "Keep"; color: Theme.text; font { pixelSize: 12; weight: Font.Medium } }
        SegmentedChoice {
            Layout.fillWidth: true; implicitHeight: 24
            enabled: Store.apiUp
            options: ["0", "1", "2", "3", "4", "5"]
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
            text: Store.imageBusy ? "Loading…" : "Load…"
            size: 11; implicitHeight: 26
            tip: "Load a Lumitron PNG from disk."
            enabled: Store.apiUp && !Store.imageBusy
            onClicked: {
                if (Store.defaultSaveUrl !== "") loadDialog.currentFolder = Store.defaultSaveUrl;
                loadDialog.open();
            }
        }
        Pill {
            Layout.fillWidth: true
            text: "Paste"; size: 11; implicitHeight: 26
            tip: "Paste a copied image, PNG file, or https:// image link from the clipboard (Ctrl+V)."
            enabled: Store.apiUp && !Store.imageBusy
            onClicked: Store.openImageClipboard()
        }
    }

    Shortcut {
        sequences: [StandardKey.Paste]
        enabled: root.visible && Store.apiUp && !Store.imageBusy
                 && !(Window.activeFocusItem && Window.activeFocusItem.hasOwnProperty("cursorPosition"))
        onActivated: Store.openImageClipboard()
    }

    SectionLabel { text: "Save & copy format" }

    SegmentedChoice {
        Layout.fillWidth: true; implicitHeight: 24
        options: [
            {
                "value": "plain1x",
                "label": "1×",
                "tip": "Plain PNG at exact panel resolution (e.g. 21×32). Smallest raw pixel file; still loadable back into Lumitron."
            },
            {
                "value": "plain10x",
                "label": "×10",
                "tip": "Plain PNG scaled 10× with crisp pixels (e.g. 210×320). Easy to view or share, and still loadable back into Lumitron."
            },
            {
                "value": "sendable",
                "label": "Sendable",
                "tip": "10× PNG carrying the full-colour panel image in both PNG metadata and a bottom static data strip so it survives messengers that strip metadata."
            }
        ]
        current: root.exportStyle
        onPicked: (v) => root.exportStyle = v
    }

    Item {
        Layout.fillWidth: true
        implicitHeight: giftSwitch.implicitHeight
        HoverHandler { id: giftHover }
        ToolTip {
            id: giftTip
            visible: giftHover.hovered
            delay: 350
            text: "Sendable only: hides the picture behind wrapped-gift pixel art. On the recipient's PC, the app keeps showing the gift until the real image has played on their panel."
            contentItem: Text {
                text: giftTip.text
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
        ToggleSwitch {
            id: giftSwitch
            anchors.fill: parent
            enabled: root.exportStyle === "sendable"
            text: "Gift wrap (surprise)"
            checked: root.exportStyle === "sendable" && root.exportSurprise
            onToggled: (next) => root.exportSurprise = next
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
                    acceptedButtons: Qt.LeftButton | Qt.RightButton
                    cursorShape: Qt.PointingHandCursor
                    onClicked: (mouse) => {
                        if (mouse.button === Qt.RightButton) {
                            root.pickedItem = thumbBox.item;
                            thumbMenu.popup();
                        } else {
                            root.openItemMenu(thumbBox.item);
                        }
                    }
                }
            }
        }
    }

    Hint {
        visible: root.actionNote !== ""
        text: root.actionNote
        color: Theme.ok
    }

    Menu {
        id: thumbMenu
        readonly property var it: root.pickedItem || ({})
        readonly property bool revealed: it.revealed !== false
        background: Rectangle {
            implicitWidth: 132
            radius: 8
            color: Theme.card
            border.color: Theme.line
        }
        MenuItem {
            text: "Copy"
            enabled: Store.apiUp && thumbMenu.revealed && Boolean(thumbMenu.it.id)
            contentItem: Text {
                text: parent.text
                color: parent.enabled ? Theme.text : Theme.faint
                font.pixelSize: 12
                verticalAlignment: Text.AlignVCenter
            }
            background: Rectangle {
                radius: 4
                color: parent.highlighted && parent.enabled ? Theme.hover : "transparent"
            }
            onTriggered: root.copyItem(thumbMenu.it)
        }
        MenuItem {
            text: "Save…"
            enabled: Store.apiUp && thumbMenu.revealed && Boolean(thumbMenu.it.id)
            contentItem: Text {
                text: parent.text
                color: parent.enabled ? Theme.text : Theme.faint
                font.pixelSize: 12
                verticalAlignment: Text.AlignVCenter
            }
            background: Rectangle {
                radius: 4
                color: parent.highlighted && parent.enabled ? Theme.hover : "transparent"
            }
            onTriggered: root.saveItem(thumbMenu.it)
        }
        MenuItem {
            text: "Delete"
            enabled: Store.apiUp && Boolean(thumbMenu.it.id)
            contentItem: Text {
                text: parent.text
                color: parent.enabled ? Theme.errText : Theme.faint
                font.pixelSize: 12
                verticalAlignment: Text.AlignVCenter
            }
            background: Rectangle {
                radius: 4
                color: parent.highlighted && parent.enabled ? Theme.hover : "transparent"
            }
            onTriggered: {
                if (thumbMenu.it.id) Store.removeRecent(thumbMenu.it.id);
            }
        }
    }

    Popup {
        id: itemPopup
        parent: Overlay.overlay
        modal: true; focus: true; padding: 14
        anchors.centerIn: parent
        width: 260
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

            RowLayout {
                visible: !itemPopup.contentItem.unrevealed
                Layout.fillWidth: true; spacing: 6
                Pill {
                    Layout.fillWidth: true; text: "Copy"; size: 11; implicitHeight: 26
                    enabled: Store.apiUp && Boolean(itemPopup.contentItem.it.id)
                    onClicked: {
                        var it = itemPopup.contentItem.it;
                        itemPopup.close();
                        root.copyItem(it);
                    }
                }
                Pill {
                    Layout.fillWidth: true; text: "Save…"; size: 11; implicitHeight: 26
                    enabled: Store.apiUp && Boolean(itemPopup.contentItem.it.id)
                    onClicked: root.saveItem(itemPopup.contentItem.it)
                }
            }

            Hint {
                visible: itemPopup.contentItem.unrevealed
                text: "Show this surprise on your panel first to reveal it here."
            }

            RowLayout {
                Layout.fillWidth: true; spacing: 6
                Pill {
                    Layout.fillWidth: true; text: "Delete"; size: 11; implicitHeight: 24; flat: true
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
