import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// "Paste a code": shows a friend's share code or link (protocol/SHARECODE.md) on the panel
// through the daemon's POST /lumitron/share. Self-contained: one line in the manager places it.
ColumnLayout {
    id: share
    spacing: 8
    property bool busy: false
    property string note: ""
    property bool noteOk: true

    function send() {
        var code = field.text.trim();
        if (code === "" || busy) return;
        busy = true; note = "";
        Store.request("POST", "/lumitron/share", { "code": code }, function(status, body) {
            busy = false;
            noteOk = status === 200 && !!body;
            note = noteOk ? "Showing a " + body.w + "×" + body.h + (body.frames > 1 ? " animation" : " picture") + " on the panel."
                          : Store.errText(status, body);
            if (noteOk) field.text = "";
        });
    }

    SectionLabel { text: "Share code" }
    RowLayout {
        Layout.fillWidth: true
        spacing: 8
        TextField {
            id: field
            objectName: "shareField"
            Layout.fillWidth: true
            placeholderText: "Paste a share code or link from a friend"
            color: Theme.text; placeholderTextColor: Theme.faint
            font.pixelSize: 12
            selectByMouse: true
            maximumLength: 32768
            background: Rectangle { radius: 6; color: Theme.fill; border.color: field.activeFocus ? Theme.accentLine : Theme.line }
            onAccepted: share.send()
        }
        Pill {
            text: share.busy ? "Sending…" : "Show"
            enabled: !share.busy && field.text.trim() !== "" && Store.apiUp
            onClicked: share.send()
        }
    }
    Hint {
        visible: share.note !== ""
        text: share.note
        color: share.noteOk ? Theme.ok : Theme.errText
    }
}
