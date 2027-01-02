import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window
import "qml/lumitron"

// Lumitron Manager: Scenes (grid + clock overlay + inspector) and Settings. Every change applies
// at once through the daemon's /lumitron/* and /screen endpoints (qml/lumitron/Store.qml).
//   qml6 lumitron_manager.qml [-- [--api http://127.0.0.1:49152] [--tab scenes|settings]]
// Keep the window title exact ("Lumitron"): KWin raises this window by caption.
ApplicationWindow {
    id: win
    title: "Lumitron"
    width: 880; height: 660
    minimumWidth: 680; minimumHeight: 460
    visible: true
    color: Theme.bg

    property string tab: Store.arg("--tab", "scenes") === "settings" ? "settings" : "scenes"
    Binding { target: Store; property: "active"; value: win.visible && win.visibility !== Window.Minimized }
    onClosing: settingsTab.stopPreview()
    Shortcut { sequences: [StandardKey.Close, "Ctrl+Q"]; onActivated: win.close() }

    // No pairing on this PC yet (a new install): open "Set up panel over USB" by itself, once per window.
    // A panel that refuses our token only gets the banner below: that PC was paired before.
    property bool setupOffered: false
    function offerSetup() {
        if (setupOffered || !Store.needsPairing || Store.pairing !== "none") return;
        setupOffered = true;
        settingsTab.openSetup();
    }
    Connections { target: Store; function onNeedsPairingChanged() { win.offerSetup(); } }
    Connections {
        target: Store
        function onFocusRequested(tabName, sceneName) {
            win.tab = tabName === "settings" ? "settings" : "scenes";
        }
    }

    DropArea {
        id: dropArea
        parent: Overlay.overlay
        anchors.fill: parent
        z: 180
        onEntered: (drag) => {
            if (drag.hasUrls) drag.accept();
            else drag.accepted = false;
        }
        onDropped: (drop) => {
            if (!drop.hasUrls || !drop.urls || drop.urls.length === 0) return;
            var fileUrl = "";
            var httpsUrl = "";
            for (var i = 0; i < drop.urls.length; i++) {
                var u = String(drop.urls[i]);
                var low = u.toLowerCase();
                if (!fileUrl && low.indexOf("file:") === 0) fileUrl = u;
                else if (!httpsUrl && low.indexOf("https://") === 0) httpsUrl = u;
            }
            if (fileUrl) {
                win.tab = "scenes";
                Store.openImagePath(fileUrl);
            } else if (httpsUrl) {
                win.tab = "scenes";
                Store.openImageUrl(httpsUrl);
            } else {
                Store.failed("Drop a .png file or an https:// image link");
            }
        }
        Rectangle {
            anchors.fill: parent
            visible: dropArea.containsDrag
            color: "#CC0B101A"
            Rectangle {
                anchors.centerIn: parent
                width: Math.min(parent.width - 80, 360); height: 120; radius: 14
                color: Theme.card; border.color: Theme.accent; border.width: 2
                ColumnLayout {
                    anchors.centerIn: parent; spacing: 6
                    Text {
                        Layout.alignment: Qt.AlignHCenter
                        text: "Drop a Lumitron image"
                        color: Theme.strong; font { pixelSize: 16; weight: Font.DemiBold }
                    }
                    Text {
                        Layout.alignment: Qt.AlignHCenter
                        text: "Shows on your panel right away"
                        color: Theme.dim; font.pixelSize: 12
                    }
                }
            }
        }
    }

    Rectangle {      // error toast, bottom centre
        id: toast
        parent: Overlay.overlay
        z: 200
        x: parent ? (parent.width - width) / 2 : 0; y: parent ? parent.height - height - 16 : 0
        width: parent ? Math.min(lbl.implicitWidth + 32, parent.width - 48) : 0; height: lbl.implicitHeight + 16
        radius: 8; color: "#E63B1D24"; border.color: "#99F87171"
        opacity: 0; visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: 160 } }
        Text {
            id: lbl
            anchors.centerIn: parent; width: Math.min(implicitWidth, toast.width - 32)
            color: Theme.errText; font.pixelSize: 12; elide: Text.ElideRight
        }
        Timer { id: hide; interval: 4000; onTriggered: toast.opacity = 0 }
        Connections { target: Store; function onFailed(text) { lbl.text = text; toast.opacity = 1; hide.restart(); } }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        Rectangle {      // top bar: tabs + connection status
            Layout.fillWidth: true
            implicitHeight: 52
            color: Theme.bar
            SegmentedChoice {
                id: tabs
                anchors { left: parent.left; leftMargin: 16; verticalCenter: parent.verticalCenter }
                implicitHeight: 32; stretch: false
                options: ["scenes", "settings"]; current: win.tab
                onPicked: (v) => win.tab = v
            }
            Rectangle {      // red dot on Settings: a PC app or panel update is waiting (Settings > Updates)
                visible: Store.anyUpdate
                anchors { right: tabs.right; top: tabs.top; rightMargin: -3; topMargin: -3 }
                width: 9; height: 9; radius: 4.5
                color: Theme.err; border.color: Theme.bar; border.width: 1.5
            }
            Rectangle {
                anchors { right: parent.right; rightMargin: 16; verticalCenter: parent.verticalCenter }
                implicitWidth: statusRow.implicitWidth + 18; implicitHeight: 26; radius: 13
                color: Theme.fill; border.color: Store.push.error ? "#66F87171" : "#16FFFFFF"
                Row {
                    id: statusRow
                    anchors.centerIn: parent
                    spacing: 7
                    Rectangle {
                        anchors.verticalCenter: parent.verticalCenter
                        width: 7; height: 7; radius: 3.5
                        color: !Store.apiUp || Store.push.error ? Theme.err : Store.panelOnline ? Theme.ok : Theme.warn
                    }
                    Text {
                        width: Math.min(implicitWidth, 280); text: Store.status; elide: Text.ElideRight
                        color: Store.push.error ? Theme.errText : "#D1D5DB"; font { pixelSize: 11; weight: Font.Medium }
                    }
                }
                MouseArea {      // a push error: click for the whole message and ways to fix it
                    anchors.fill: parent
                    enabled: Boolean(Store.push.error)
                    cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                    onClicked: pushErrorPopup.open()
                }
            }
            Popup {
                id: pushErrorPopup
                parent: Overlay.overlay
                modal: true; focus: true; padding: 16
                x: parent ? parent.width - width - 16 : 0; y: 56
                width: 380
                property string retryMessage: ""
                onOpened: retryMessage = ""
                background: Rectangle { radius: 12; color: Theme.card; border.color: Theme.line }
                contentItem: ColumnLayout {
                    spacing: 10
                    SectionLabel { text: "Couldn't send the settings to the panel" }
                    TextEdit {      // the whole message, selectable to copy
                        Layout.fillWidth: true
                        text: Store.push.error || "Sent: the panel has the current settings now."
                        readOnly: true; selectByMouse: true; wrapMode: TextEdit.Wrap
                        color: Store.push.error ? Theme.errText : Theme.ok; font.pixelSize: 12
                    }
                    Hint {
                        text: "The app retries on its own every few seconds, and a brief failure while the panel restarts "
                              + "or changes scene is normal. If it keeps failing: retry now; if the panel doesn't answer, "
                              + "restart it over USB; if it's offline, set its Wi-Fi up again."
                    }
                    Flow {
                        Layout.fillWidth: true; spacing: 6
                        Pill {
                            text: "Retry now"; size: 11; implicitHeight: 24; selected: true
                            onClicked: Store.request("POST", "/lumitron", { "action": "push" }, function(code, body) {
                                pushErrorPopup.retryMessage = code === 200 ? "Retrying…" : Store.errText(code, body);
                                Store.poll();
                            })
                        }
                        Pill {
                            text: "Restart panel"; size: 11; implicitHeight: 24
                            onClicked: Store.request("POST", "/panel-restart", {}, function(code, body) {
                                pushErrorPopup.retryMessage = code === 200 ? "Restarting the panel over USB…" : Store.errText(code, body);
                            })
                        }
                        Pill {
                            text: "Set up Wi-Fi again…"; size: 11; implicitHeight: 24; flat: true
                            onClicked: { pushErrorPopup.close(); win.tab = "settings"; }
                        }
                        Pill { text: "Close"; size: 11; implicitHeight: 24; flat: true; onClicked: pushErrorPopup.close() }
                    }
                    Text {
                        visible: pushErrorPopup.retryMessage !== ""
                        Layout.fillWidth: true; wrapMode: Text.WordWrap
                        text: pushErrorPopup.retryMessage; color: Theme.dim; font.pixelSize: 11
                    }
                }
            }
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: "#16FFFFFF" }
        }

        Rectangle {      // unreadable lumitron.json
            visible: Boolean(Store.st.config_error)
            Layout.fillWidth: true; implicitHeight: 30; color: "#28F87171"
            Text {
                anchors { fill: parent; leftMargin: 16; rightMargin: 16 }
                text: "Panel settings error: " + (Store.st.config_error || "")
                color: Theme.errText; font.pixelSize: 11; elide: Text.ElideRight; verticalAlignment: Text.AlignVCenter
            }
        }

        Rectangle {      // this PC isn't paired with the panel: the only way in is USB setup
            visible: Store.needsPairing || Store.unpairedPanel !== null
            Layout.fillWidth: true
            implicitHeight: 36
            color: "#28F59E0B"
            RowLayout {
                anchors { fill: parent; leftMargin: 16; rightMargin: 16 }
                spacing: 10
                Text {
                    Layout.fillWidth: true
                    text: Store.unpairedPanel !== null
                        ? "Lumitron " + Store.unpairedPanel.device_id + " is connected on the network"
                          + (Store.usbPort !== "" ? " (and over USB on " + Store.usbPort + ")" : "")
                          + ", but it needs to be paired with this PC."
                        : Store.pairing === "refused"
                        ? (Store.usbPort !== ""
                           ? "Lumitron " + (Store.st.device_id || "") + " is connected (" + Store.usbPort + "), but it needs to be paired with this PC."
                           : "Found Lumitron " + (Store.st.device_id || "") + ", but this PC isn't paired with it. Plug it in over USB to pair.")
                        : Store.usbPort !== ""
                        ? "A Lumitron panel is connected over USB (" + Store.usbPort + "), but it needs to be paired with this PC."
                        : "This PC isn't paired with a Lumitron panel yet. Plug the panel in over USB to pair."
                    color: Theme.warn
                    font { pixelSize: 12; weight: Font.Medium }
                    elide: Text.ElideRight
                    verticalAlignment: Text.AlignVCenter
                }
                Pill {
                    text: "Pair over USB…"
                    size: 11; implicitHeight: 24; selected: true
                    onClicked: settingsTab.openSetup()
                }
            }
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: "#16FFFFFF" }
        }

        Rectangle {      // the panel is on USB but silent on the network: restart it, or set its Wi-Fi up again
            visible: Store.usbOnly || (Store.restartMessage !== "" && !Store.panelOnline)
            Layout.fillWidth: true
            implicitHeight: 36
            color: "#28F59E0B"
            RowLayout {
                anchors { fill: parent; leftMargin: 16; rightMargin: 16 }
                spacing: 10
                Text {
                    Layout.fillWidth: true
                    text: Store.restartMessage !== "" ? Store.restartMessage
                        : "The panel is plugged in over USB but isn't answering on the network. It may need to be paired, be stuck, or need its Wi-Fi updated."
                    color: Theme.warn
                    font { pixelSize: 12; weight: Font.Medium }
                    elide: Text.ElideRight
                    verticalAlignment: Text.AlignVCenter
                }
                Pill {
                    text: Store.restarting ? "Restarting…" : "Restart panel"
                    size: 11; implicitHeight: 24; selected: true
                    enabled: !Store.restarting && Store.usbPort !== ""
                    onClicked: Store.restartPanel(false)
                }
                Pill {
                    text: "Hard restart"
                    size: 11; implicitHeight: 24
                    enabled: !Store.restarting && Store.usbPort !== ""
                    onClicked: Store.restartPanel(true)
                }
                Pill {
                    text: "Pair / Set up…"
                    size: 11; implicitHeight: 24
                    enabled: !Store.restarting
                    onClicked: settingsTab.openSetup()
                }
            }
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: "#16FFFFFF" }
        }

        Rectangle {      // panel firmware update available / in progress / blocked
            id: updateBanner
            readonly property string uState: Store.updateState
            readonly property string reason: Store.updateError || Store.updateReason
            readonly property bool blocked: (uState === "available" && Store.updateReason !== "") || uState === "failed" || Store.updateError !== ""
            readonly property var prog: Array.isArray(Store.update.progress) ? Store.update.progress : null
            readonly property string holdText: Store.updateHold ? (Store.updateVersion
                ? " · automatic updates paused after a rollback: Update now resumes them"
                : " · automatic updates paused after a rollback") : ""
            readonly property string bannerText: mainText + (Store.updateBusy || Store.updateRequested ? "" : holdText)
            readonly property string mainText: {
                if (uState === "checking" || Store.updateRequested)
                    return Store.updateVersion ? "Checking update v" + Store.updateVersion + "…" : "Checking for panel update…";
                if (uState === "downloading") {
                    var p = prog && prog.length >= 2 ? " (" + prog[0] + "/" + prog[1] + ")" : "";
                    return "Downloading update" + (Store.updateVersion ? " v" + Store.updateVersion : "") + p + "…";
                }
                if (uState === "installing")
                    return "Installing update" + (Store.updateVersion ? " v" + Store.updateVersion : "") + " — panel restarting…";
                if (Store.checkFailed && !Store.updateError)
                    return "Couldn't check for panel updates" + (reason ? ": " + reason : "");
                if (uState === "failed")
                    return "Update failed" + (reason ? ": " + reason : "");
                if (uState === "available" && Store.updateVersion)
                    return "Update available: v" + Store.updateVersion + (reason ? " — " + reason : "");
                if (!reason && Store.updateHold)
                    return "Panel rolled back";
                return reason;
            }
            visible: Store.panelOnline && (
                Store.updateHold
                || (uState === "available" && Store.updateVersion !== "")
                || Store.updateBusy
                || Store.updateRequested
                || (uState === "failed" && reason !== "")
                || Store.updateError !== ""
            )
            Layout.fillWidth: true
            implicitHeight: 36
            color: blocked ? "#28F59E0B" : "#2438BDF8"
            RowLayout {
                anchors { fill: parent; leftMargin: 16; rightMargin: 16 }
                spacing: 10
                Text {
                    Layout.fillWidth: true
                    text: updateBanner.bannerText
                    color: updateBanner.blocked ? Theme.warn : Theme.accentText
                    font { pixelSize: 12; weight: Font.Medium }
                    elide: Text.ElideRight
                    verticalAlignment: Text.AlignVCenter
                }
                Pill {
                    visible: !Store.updateBusy && !Store.updateRequested && !Boolean(Store.update.trial)
                        && Store.update.reason !== "abi" && Store.update.reason !== "boot layer too old"
                        && (updateBanner.uState === "available" || updateBanner.uState === "failed")
                        && Store.updateVersion !== ""       // nothing to install after a failed check
                    text: Store.updateNeedsMain ? "Update on USB power…" : "Update now"
                    size: 11; implicitHeight: 24; selected: true
                    onClicked: Store.updateNeedsMain ? usbUpdatePopup.open() : Store.installUpdate()
                }
                UsbUpdatePopup { id: usbUpdatePopup }
                Pill {      // a failed check, or a rolled-back panel that hasn't found its update yet
                    visible: !Store.updateBusy && !Store.updateRequested && !Store.panelChecking && Store.updateVersion === ""
                        && (Store.checkFailed || Store.updateHold)
                    text: Store.checkFailed ? "Try again" : "Check now"
                    size: 11; implicitHeight: 24; selected: !Store.checkFailed; flat: Store.checkFailed
                    onClicked: Store.checkPanelUpdate()
                }
                Pill {
                    visible: updateBanner.uState === "failed" && !Store.updateBusy
                    text: "Dismiss"
                    size: 11; implicitHeight: 24; flat: true
                    onClicked: Store.dismissUpdate()
                }
            }
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: "#16FFFFFF" }
        }

        StackLayout {
            Layout.fillWidth: true; Layout.fillHeight: true
            currentIndex: win.tab === "settings" ? 1 : 0

            RowLayout {
                spacing: 0
                ScrollView {
                    Layout.fillWidth: true; Layout.fillHeight: true
                    contentWidth: availableWidth; padding: 16; clip: true
                    ColumnLayout {
                        width: parent.width
                        spacing: 14
                        SectionLabel { text: "Scenes" }
                        Hint {
                            visible: Store.scenes.length === 0
                            Layout.topMargin: 12
                            text: Store.apiUp ? "No scenes yet — waiting for the panel to report its catalogue." : "Starting Lumitron…"
                        }
                        Flow {
                            visible: Store.scenes.length > 0
                            Layout.fillWidth: true
                            spacing: 10
                            Repeater {
                                model: Store.scenes
                                SceneTile {
                                    required property var modelData
                                    item: modelData
                                    active: Store.reported.scene === modelData.name
                                    inspected: Store.inspectedKey === modelData.name
                                    switching: Store.switchingTo(modelData.name)
                                    ownClock: Store.sceneClock(modelData.name) !== null
                                    supportsPortrait: Store.sceneSupports(modelData, "portrait")
                                    supportsLandscape: Store.sceneSupports(modelData, "landscape")
                                    incompatible: !Store.sceneCompatible(modelData)
                                    onClicked: {
                                        if (incompatible) { Store.inspectedKey = modelData.name; return; }
                                        Store.selectScene(modelData.name);
                                    }
                                }
                            }
                        }
                        Rectangle { Layout.fillWidth: true; Layout.topMargin: 6; height: 1; color: "#14FFFFFF" }
                        SectionLabel { text: "Overlays" }
                        Flow {
                            Layout.fillWidth: true
                            spacing: 10
                            SceneTile {      // first click selects the clock (turning it on if off); a click on the selected tile toggles it
                                item: Store.clockItem; active: Store.clockOn; inspected: Store.inspectedKey === "overlay:clock"
                                onClicked: {
                                    if (inspected) { Store.setClock(!Store.clockOn); return; }
                                    Store.inspectedKey = "overlay:clock";
                                    if (!Store.clockOn) Store.setClock(true);
                                }
                            }
                            SceneTile {      // marquee overlay: scrolling messages, weather, alerts and news over any scene
                                item: Store.marqueeItem; active: Store.marqueeOn; inspected: Store.inspectedKey === "overlay:marquee"
                                onClicked: {
                                    if (inspected) { Store.setMarquee(!Store.marqueeOn); return; }
                                    Store.inspectedKey = "overlay:marquee";
                                    if (!Store.marqueeOn) Store.setMarquee(true);
                                }
                            }
                        }
                        SharePaste { Layout.fillWidth: true; Layout.topMargin: 6 }
                    }
                }
                SceneInspector { Layout.preferredWidth: 276; Layout.fillHeight: true; Layout.margins: 16; Layout.leftMargin: 4 }
            }

            SettingsTab { id: settingsTab; tabActive: win.tab === "settings" }
        }
    }
}
