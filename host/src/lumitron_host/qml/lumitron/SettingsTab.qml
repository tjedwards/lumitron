import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Settings tab: global brightness & HDR, orientation (live preview on the panel), status LED
// (level, solid base colors, pulsing alerts with a flash count), lock / idle and the hot corner.
// Defaults are those of lumitron_config.DEFAULT_SETTINGS.
ScrollView {
    id: root
    property bool tabActive: false
    readonly property bool invertX: Store.setting("orientation.invert_x", false) === true
    readonly property bool invertY: Store.setting("orientation.invert_y", false) === true
    readonly property bool landscape: Store.setting("orientation.landscape", false) === true

    // Orientation preview: on while the card is hovered or pinned, renewed every 10 s,
    // paused while the window is hidden, ended when the tab is left or the window closes.
    property bool pinned: false
    property bool previewSent: false
    readonly property bool previewWanted: tabActive && Store.active && (hover.hovered || pinned)
    function sendPreview(show, ix, iy, land) {
        if (!show && !previewSent) return;
        previewSent = show;
        if (show) renew.restart(); else renew.stop();
        Store.preview(
            show,
            ix === undefined ? invertX : ix,
            iy === undefined ? invertY : iy,
            land === undefined ? landscape : land
        );
    }
    function stopPreview() { pinned = false; sendPreview(false); }
    onPreviewWantedChanged: sendPreview(previewWanted)
    onTabActiveChanged: if (!tabActive) stopPreview()
    Component.onDestruction: sendPreview(false)
    Timer { id: renew; interval: 10000; repeat: true; onTriggered: root.sendPreview(true) }

    component Level: BrightnessSlider {
        property string path; property real dflt
        Layout.fillWidth: true
        value: Number(Store.setting(path, dflt))
        enabled: Store.editable
        onCommitted: (v) => Store.putSetting(path, v)
    }
    component LedRow: RowLayout {        // defN 0: a solid base state, else a pulse with a flash count
        id: led
        property string key; property string label; property var defColor; property int defN: 0
        readonly property string path: "status_led.states." + key
        readonly property var color: Store.setting(path + ".color", defColor)
        readonly property var rgb: Array.isArray(color) && color.length === 3 ? color : defColor
        readonly property real setN: Number(Store.setting(path + ".n", defN))
        readonly property int n: setN >= 1 && setN <= 9 ? Math.round(setN) : defN
        Layout.fillWidth: true
        enabled: Store.editable
        spacing: 10
        Pill { rgb: led.rgb; onClicked: picker.openFor(led.label, led.rgb, (c) => Store.putSetting(led.path + ".color", c)) }
        Text { text: led.label; color: Theme.text; font.pixelSize: 12; Layout.fillWidth: true }
        Text { visible: led.defN === 0; text: "Solid"; color: Theme.faint; font.pixelSize: 11 }
        Pill {
            visible: led.defN > 0; text: "−"; implicitWidth: 22; implicitHeight: 22; enabled: led.n > 1
            onClicked: Store.putSetting(led.path + ".n", led.n - 1)
        }
        Text {
            visible: led.defN > 0; text: led.n + "×"; color: Theme.strong; horizontalAlignment: Text.AlignHCenter
            Layout.preferredWidth: 24; font { pixelSize: 12; weight: Font.DemiBold }
        }
        Pill {
            visible: led.defN > 0; text: "+"; implicitWidth: 22; implicitHeight: 22; enabled: led.n < 9
            onClicked: Store.putSetting(led.path + ".n", led.n + 1)
        }
    }
    component Divider: Rectangle { Layout.fillWidth: true; height: 1; color: "#12FFFFFF" }
    component Caption: Text { color: Theme.dim; font { pixelSize: 11; weight: Font.Medium } }

    contentWidth: availableWidth
    topPadding: 16; bottomPadding: 16
    clip: true

    ColumnLayout {
        x: Math.max(16, (root.availableWidth - width) / 2)
        width: Math.min(root.availableWidth - 32, 680)
        spacing: 14

        Card {
            title: "Global Brightness"
            Layout.fillWidth: true
            spacing: 14
            Level { label: "Brightness"; path: "brightness.standard"; dflt: 1.0 }
            Level { label: "HDR"; path: "brightness.hdr"; dflt: 1.0 }
            Hint { text: "Master level for every scene and the clock. Per-scene levels in the Scenes tab are relative to this (100 % = this level)." }
        }

        Card {
            Layout.fillWidth: true
            border.color: root.previewWanted ? "#6638BDF8" : Theme.line
            HoverHandler { id: hover }
            RowLayout {
                spacing: 8
                SectionLabel { text: "Orientation"; Layout.fillWidth: true }
                Badge { visible: root.previewWanted || Store.obj(Store.st.orientation_preview).active === true; text: "Previewing" }
                Pill {
                    text: root.pinned ? "Stop preview" : "Preview"; size: 10; implicitHeight: 22; selected: root.pinned
                    onClicked: root.pinned = !root.pinned
                }
            }
            RowLayout {
                spacing: 10
                enabled: Store.editable
                Text { text: "Layout"; color: Theme.text; font.pixelSize: 12; Layout.fillWidth: true }
                Pill {
                    text: "Portrait"; size: 11; implicitHeight: 24; selected: !root.landscape
                    onClicked: {
                        if (!root.landscape) return;
                        Store.setLandscape(false);
                        root.sendPreview(true, root.invertX, root.invertY, false);
                    }
                }
                Pill {
                    text: "Landscape (90°)"; size: 11; implicitHeight: 24; selected: root.landscape
                    onClicked: {
                        if (root.landscape) return;
                        Store.setLandscape(true);
                        root.sendPreview(true, root.invertX, root.invertY, true);
                    }
                }
            }
            RowLayout {
                spacing: 24
                enabled: Store.editable
                ToggleSwitch {
                    Layout.fillWidth: true; text: "Flip left/right"; checked: root.invertX
                    onToggled: (next) => { Store.putSetting("orientation.invert_x", next); root.sendPreview(true, next, root.invertY, root.landscape); }
                }
                ToggleSwitch {
                    Layout.fillWidth: true; text: "Flip upside down"; checked: root.invertY
                    onToggled: (next) => { Store.putSetting("orientation.invert_y", next); root.sendPreview(true, root.invertX, next, root.landscape); }
                }
            }
            Hint { text: "Hover or toggle here to display T / B / L / R orientation markers live on the panel. Portrait/Landscape swaps axes; flips adjust left/right and top/bottom in the active view." }
        }

        Card {
            title: "Status LED"
            Layout.fillWidth: true
            Level { label: "LED level"; path: "status_led.level"; dflt: 0.1 }
            Divider {}
            Caption { text: "Base states (always solid)" }
            ColumnLayout {
                spacing: 6
                LedRow { key: "error"; label: "Error"; defColor: [255, 0, 0] }
                LedRow { key: "ok_pc"; label: "PC connected"; defColor: [0, 255, 220] }
                LedRow { key: "ok"; label: "Standalone OK"; defColor: [0, 255, 0] }
            }
            Divider {}
            Caption { text: "Intermittent alerts (flashes over base)" }
            ColumnLayout {
                spacing: 6
                LedRow { key: "wifi"; label: "No Wi-Fi"; defColor: [255, 96, 0]; defN: 2 }
                LedRow { key: "time"; label: "No valid time"; defColor: [255, 220, 0]; defN: 1 }
                LedRow { key: "usb"; label: "USB power"; defColor: [255, 150, 0]; defN: 3 }
                LedRow { key: "boot"; label: "Booting"; defColor: [255, 255, 255]; defN: 1 }
            }
        }

        Card {
            title: "When the PC is locked or idle"
            Layout.fillWidth: true
            SegmentedChoice {
                Layout.fillWidth: true; options: [{ "value": "nothing", "label": "Do nothing" }, "dim", "blank"]
                enabled: Store.editable; current: Store.setting("lock_idle.action", "") || "nothing"
                onPicked: (v) => Store.putSetting("lock_idle.action", v)
            }
            Level { visible: Store.setting("lock_idle.action", "") === "dim"; label: "Dim to"; path: "lock_idle.level"; dflt: 0.2 }
            Hint { text: "Applied while your PC is locked or away; the panel returns to your selection automatically." }
        }

        Card {
            id: updatesCard
            title: "Updates"
            Layout.fillWidth: true
            property bool leftBeta: false
            function when(t) {
                if (typeof t !== "number" || t <= 0) return "";
                var d = new Date(t * 1000);
                var today = new Date().toDateString() === d.toDateString();
                return "checked " + (today ? "today " + d.toLocaleTimeString(Qt.locale(), Locale.ShortFormat)
                                              : d.toLocaleDateString(Qt.locale(), Locale.ShortFormat));
            }
            readonly property var hu: Store.hostUpdate
            readonly property string hostLine: {
                if (!Store.apiUp) return "Daemon offline";
                if (hu.off === true) return "Update checks are off";
                if (!Store.hostUpdatesOn) return hu.disabled ? "Update checks are off: " + hu.disabled : "Update checks are off";
                if (Store.hostChecking || hu.checking) return "Checking…";
                if (hu.installing) return hu.kind === "uv-tool" ? "Installing update…" : "Downloading update…";
                if (hu.scheduled && (!Store.hostUpdateVersion || hu.scheduled === Store.hostUpdateVersion))
                    return "v" + hu.scheduled + " installs the next time Lumitron starts";
                if (Store.hostUpdateVersion) return "v" + Store.hostUpdateVersion + " available";
                if (hu.error) return "Couldn't check: " + hu.error;
                return hu.last_checked ? "Up to date · " + when(hu.last_checked) : "Not checked yet";
            }
            readonly property string panelLine: panelStatus
                + (Store.panelOnline && Store.updateHold ? " · automatic updates paused after a rollback" : "")
            readonly property string panelStatus: {
                if (!Store.panelOnline) return "Panel offline";
                if (Store.panelChecking || Store.updateState === "checking") return "Checking…";
                if (Store.updateBusy) return Store.updateState === "downloading" ? "Downloading…" : "Installing…";
                if (Store.updateError) return Store.updateError;
                if (Store.panelUpdateVersion) return "v" + Store.panelUpdateVersion + " available" + (Store.updateReason ? " · " + Store.updateReason : "");
                if (Store.checkFailed) return "Couldn't check" + (Store.updateReason ? ": " + Store.updateReason : "");
                if (Store.updateState === "failed") return "Update failed" + (Store.updateReason ? ": " + Store.updateReason : "");
                return Store.updateState === "unknown" ? "Not set up for updates" : "Up to date";
            }

            component UpdateRow: RowLayout {
                property string label; property string version; property string line
                property bool hasUpdate: false; property bool canCheck: true; property bool canUpdate: hasUpdate
                property bool canSchedule: false
                signal check(); signal install(); signal schedule()
                Layout.fillWidth: true
                spacing: 10
                Rectangle {      // red dot: an update is waiting
                    width: 8; height: 8; radius: 4; color: Theme.err
                    opacity: hasUpdate ? 1 : 0
                    Layout.alignment: Qt.AlignVCenter
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 1
                    Text { text: label + (version ? "  v" + version : ""); color: Theme.text; font { pixelSize: 13; weight: Font.Medium } }
                    Text { Layout.fillWidth: true; text: line; color: hasUpdate ? Theme.accentText : Theme.dim; font.pixelSize: 11; elide: Text.ElideRight }
                }
                Pill { text: "Check now"; size: 11; implicitHeight: 24; flat: true; enabled: canCheck; onClicked: check() }
                Pill { visible: canUpdate && canSchedule; text: "At next start"; size: 11; implicitHeight: 24; flat: true; onClicked: schedule() }
                Pill { visible: canUpdate; text: "Update now"; size: 11; implicitHeight: 24; selected: true; onClicked: install() }
            }

            UpdateRow {
                label: "PC app"
                version: String(updatesCard.hu.current || "")
                line: updatesCard.hostLine
                hasUpdate: Store.hostUpdateVersion !== ""
                canCheck: Store.apiUp && Store.hostUpdatesOn && !Store.hostChecking
                onCheck: Store.checkHostUpdate()
                canUpdate: hasUpdate && !updatesCard.hu.installing
                canSchedule: updatesCard.hu.kind === "installer" && updatesCard.hu.scheduled !== Store.hostUpdateVersion
                onInstall: Store.installHostUpdate()
                onSchedule: Store.scheduleHostUpdate()
            }
            ToggleSwitch {
                Layout.leftMargin: 18
                text: "Check for PC app updates"
                enabled: Store.apiUp && !updatesCard.hu.installing
                checked: updatesCard.hu.off !== true
                onToggled: (next) => Store.setHostUpdateChecks(next)
            }
            TextEdit {      // the command to run (Linux), or why the update could not start; selectable to copy
                visible: Store.hostUpdateMessage !== ""
                Layout.fillWidth: true; Layout.leftMargin: 18
                text: Store.hostUpdateMessage
                readOnly: true; selectByMouse: true; wrapMode: TextEdit.Wrap
                color: Store.hostUpdateFailed ? Theme.errText : Theme.accentText
                font { pixelSize: 11; family: "monospace" }
            }
            Divider {}
            UpdateRow {
                label: "Panel"
                version: Store.panelOnline ? String(Store.update.current || "") : ""
                line: updatesCard.panelLine
                hasUpdate: Store.panelUpdateVersion !== ""
                canCheck: Store.panelOnline && !Store.panelChecking && !Store.updateBusy && Store.updateState !== "unknown"
                canUpdate: hasUpdate && !Store.updateBusy && !Boolean(Store.update.trial)
                    && Store.update.reason !== "abi" && Store.update.reason !== "boot layer too old"
                onCheck: Store.checkPanelUpdate()
                onInstall: Store.updateNeedsMain ? usbUpdatePopup.open() : Store.installUpdate()
            }
            RowLayout {      // the panel's update channel (its device.json): beta gets new features first
                Layout.fillWidth: true; Layout.leftMargin: 18
                spacing: 10
                visible: Store.panelOnline && Store.updateChannel !== ""
                Text { text: "Panel channel"; color: Theme.dim; font.pixelSize: 12; Layout.alignment: Qt.AlignVCenter }
                SegmentedChoice {
                    stretch: false
                    options: [{ "value": "stable", "label": "Stable" },
                              { "value": "beta", "label": "Beta", "tip": "Test releases: new features first, may have bugs" }]
                    enabled: !Store.updateBusy && !Store.panelChecking && !Store.channelSaving
                    current: Store.updateChannel
                    onPicked: (v) => {
                        if (v === Store.updateChannel) return;
                        if (v === "beta") { betaPopup.open(); return; }
                        updatesCard.leftBeta = true;
                        Store.setPanelChannel(v);
                    }
                }
                Item { Layout.fillWidth: true }
            }
            Hint {
                visible: Store.panelOnline && (Store.updateChannel === "beta" || updatesCard.leftBeta)
                Layout.leftMargin: 18
                text: updatesCard.leftBeta && Store.updateChannel === "stable"
                    ? "Switched to Stable. If your panel is on a newer beta, it stays on its current version until a newer stable release comes out."
                    : "On Beta, the panel gets test releases early. Switching back to Stable keeps it on its current version until a newer stable release comes out."
            }
            Hint { text: "Lumitron checks once a day and shows a notification when an update is ready." }
        }

        Card {      // live chip temperature and 24 h history (the daemon re-reads the panel's `diag` every minute)
            id: healthCard
            Layout.fillWidth: true
            property bool expanded: false
            readonly property var t: Store.temp
            readonly property bool has: Store.panelOnline && typeof t.c === "number"
            function bandColor(b) { return b === "hot" ? Theme.err : b === "warm" ? Theme.warn : Theme.ok; }
            function bandText(b) { return b === "hot" ? "Hot" : b === "warm" ? "Warm" : "Normal"; }
            readonly property var hh: Store.health
            readonly property var hist: Array.isArray(hh.history) ? hh.history : []
            readonly property var rc: hh.restarts || ({})
            readonly property real tNow: typeof hh.now === "number" ? hh.now : Date.now() / 1000
            function series(i) { return hist.map(p => [p[0], p[i]]); }

            Item {
                Layout.fillWidth: true
                implicitWidth: advHeader.implicitWidth
                implicitHeight: advHeader.implicitHeight
                RowLayout {
                    id: advHeader
                    anchors { left: parent.left; right: parent.right }
                    spacing: 8
                    SectionLabel { text: "Advanced"; Layout.fillWidth: true }
                    Text {
                        visible: !healthCard.expanded && healthCard.has && healthCard.t.band !== "normal"
                        text: "Chip " + healthCard.t.c + " °C · " + healthCard.bandText(healthCard.t.band)
                        color: healthCard.bandColor(healthCard.t.band)
                        font { pixelSize: 11; weight: Font.Medium }
                    }
                    Text {
                        text: healthCard.expanded ? "Hide panel health  ▾" : "Panel health  ▸"
                        color: advMa.containsMouse ? Theme.text : Theme.dim
                        font.pixelSize: 11
                    }
                }
                MouseArea {
                    id: advMa
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: healthCard.expanded = !healthCard.expanded
                }
            }

            ColumnLayout {
                visible: healthCard.expanded
                Layout.fillWidth: true
                spacing: 12

                SectionLabel { text: "Panel health" }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    Rectangle {
                        implicitWidth: 8; implicitHeight: 8; radius: 4
                        color: healthCard.has ? healthCard.bandColor(healthCard.t.band) : Theme.dim
                        Layout.alignment: Qt.AlignVCenter
                    }
                    Text {
                        Layout.fillWidth: true
                        text: !Store.panelOnline ? "Panel offline"
                            : !healthCard.has ? "Chip temperature not reported (needs newer panel firmware)"
                            : "Chip " + healthCard.t.c + " °C · " + healthCard.bandText(healthCard.t.band)
                              + (typeof healthCard.t.max_c === "number" ? "  ·  hottest " + healthCard.t.max_c + " °C since it started" : "")
                        color: healthCard.has && healthCard.t.band !== "normal" ? healthCard.bandColor(healthCard.t.band) : Theme.text
                        font { pixelSize: 13; weight: Font.Medium }
                        elide: Text.ElideRight
                    }
                }
                Timer {      // the daemon samples once a minute; fetch while this section is shown
                    interval: 60000; repeat: true; triggeredOnStart: true
                    running: healthCard.expanded && healthCard.visible && Store.apiUp
                    onTriggered: Store.pollHealth()
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 14
                    Text { text: "Unexpected restarts"; color: Theme.dim; font.pixelSize: 12 }
                    Repeater {
                        model: ["1h", "8h", "24h"]
                        Text {
                            readonly property var n: healthCard.rc[modelData]
                            text: "last " + modelData.replace("h", " h") + ": " + (typeof n === "number" ? n : "–")
                            color: typeof n === "number" && n > 0 ? Theme.warn : Theme.text
                            font { pixelSize: 12; weight: Font.Medium }
                        }
                    }
                    Item { Layout.fillWidth: true }
                }
                HistoryChart {
                    title: "Chip temperature, last 24 h (red ticks: restarts)"; unit: "°C"
                    points: healthCard.series(1); markers: healthCard.hh.restart_at || []
                    tMin: healthCard.tNow - 86400; tMax: healthCard.tNow; step: healthCard.hh.step_s || 300
                    color: Theme.accent
                    limits: [{ "value": healthCard.t.warm_c || 70, "color": Theme.warn }]
                }
                HistoryChart {
                    title: "Free memory (lowest per 5 min)"; unit: "KB"; floor: 0
                    points: healthCard.series(2); markers: healthCard.hh.restart_at || []
                    tMin: healthCard.tNow - 86400; tMax: healthCard.tNow; step: healthCard.hh.step_s || 300
                    color: Theme.ok
                    limits: [{ "value": 600, "color": Theme.err }]
                }
                HistoryChart {
                    title: "Code memory, largest free block (restarts below the red line)"; unit: "KB"; floor: 0
                    points: healthCard.series(3); markers: healthCard.hh.restart_at || []
                    tMin: healthCard.tNow - 86400; tMax: healthCard.tNow; step: healthCard.hh.step_s || 300
                    color: Theme.accentText
                    limits: [{ "value": healthCard.hh.low_exec_kb || 16, "color": Theme.err }]
                }
                Hint {
                    text: "The ESP32's own sensor runs well above room temperature. Normal: under " + (healthCard.t.warm_c || 70)
                        + " °C. Warm: " + (healthCard.t.warm_c || 70) + "–" + ((healthCard.t.hot_c || 85) - 1)
                        + " °C, check the airflow around the board. Hot: " + (healthCard.t.hot_c || 85)
                        + " °C or more, the module's limit: expect restarts."
                }
            }
        }

        Card {
            title: "Phone remote"
            Layout.fillWidth: true
            Hint { text: "Control this panel from your phone over Wi-Fi even when your PC is off. Scan the QR code to pair automatically, or open the panel address directly and enter the 4-digit PIN shown on the panel." }
            Pill {
                text: "Show QR code…"; enabled: Store.apiUp
                onClicked: { phoneQrPopup.useIp = false; Store.pollPhoneQr(); phoneQrPopup.open(); }
            }
        }

        Card {
            title: "Panel setup"
            Layout.fillWidth: true
            Hint { text: "New panel, new Wi-Fi network or a new PC? Plug the panel in over USB to set its Wi-Fi and timezone and pair it with this PC." }
            Pill { text: "Set up panel over USB…"; enabled: Store.apiUp; onClicked: setup.openSetup() }
        }
    }

    function openSetup() { setup.openSetup(); }   // the window's "Pair over USB" banner and first start

    ColorPickerPopup { id: picker }
    PanelSetup { id: setup }
    UsbUpdatePopup { id: usbUpdatePopup }
    Popup {
        id: phoneQrPopup
        parent: Overlay.overlay
        modal: true; focus: true; padding: 18
        width: 360
        property bool useIp: false
        readonly property var qr: Store.obj(Store.phoneQr)
        readonly property bool hasBoth: Boolean(qr.svg_data_uri) && Boolean(qr.ip_svg_data_uri) && qr.url !== qr.ip_url
        readonly property string activeSvg: useIp && qr.ip_svg_data_uri ? String(qr.ip_svg_data_uri) : String(qr.svg_data_uri || "")
        readonly property string activeDisplayUrl: useIp && qr.display_ip_url ? String(qr.display_ip_url) : String(qr.display_url || "")
        x: parent ? Math.round((parent.width - width) / 2) : 0
        y: parent ? Math.round((parent.height - height) / 4) : 0
        background: Rectangle { radius: 12; color: Theme.card; border.color: Theme.line }
        contentItem: ColumnLayout {
            spacing: 12
            SectionLabel { text: "Control from your phone" }
            Text {
                visible: !phoneQrPopup.activeSvg
                Layout.fillWidth: true; wrapMode: Text.WordWrap
                color: Theme.dim; font.pixelSize: 12
                text: "No panel address known yet. Wait for the panel to connect on the LAN or pair it over USB first."
            }
            Rectangle {
                visible: phoneQrPopup.activeSvg !== ""
                Layout.alignment: Qt.AlignHCenter
                width: 212; height: 212; radius: 10; color: "#FFFFFF"
                Image {
                    anchors.centerIn: parent
                    width: 196; height: 196
                    source: phoneQrPopup.activeSvg
                    fillMode: Image.PreserveAspectFit
                    smooth: false
                }
            }
            TextEdit {
                visible: phoneQrPopup.activeDisplayUrl !== ""
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                readOnly: true; selectByMouse: true
                color: Theme.accentText
                font { family: "monospace"; pixelSize: 12; weight: Font.Medium }
                text: phoneQrPopup.activeDisplayUrl
            }
            RowLayout {
                visible: phoneQrPopup.hasBoth
                Layout.alignment: Qt.AlignHCenter
                spacing: 6
                Pill { text: ".local name"; size: 11; implicitHeight: 24; selected: !phoneQrPopup.useIp; onClicked: phoneQrPopup.useIp = false }
                Pill { text: "IP address"; size: 11; implicitHeight: 24; selected: phoneQrPopup.useIp; onClicked: phoneQrPopup.useIp = true }
            }
            Text {
                Layout.fillWidth: true; wrapMode: Text.WordWrap
                color: Theme.dim; font.pixelSize: 11; lineHeight: 1.3
                text: phoneQrPopup.qr.has_token
                    ? "This QR code includes your panel's LAN token so your phone pairs immediately. Without scanning, open the address above and tap 'Show PIN on panel'."
                    : "Open the address above on any phone on the same Wi-Fi network."
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                Pill { text: "Close"; size: 11; implicitHeight: 26; flat: true; onClicked: phoneQrPopup.close() }
            }
        }
    }
    Popup {
        id: betaPopup
        parent: Overlay.overlay
        modal: true; focus: true; padding: 16
        width: 400
        x: parent ? Math.round((parent.width - width) / 2) : 0
        y: parent ? Math.round((parent.height - height) / 3) : 0
        background: Rectangle { radius: 12; color: Theme.card; border.color: Theme.line }
        contentItem: ColumnLayout {
            spacing: 10
            SectionLabel { text: "Switch panel to Beta?" }
            Text {
                Layout.fillWidth: true; wrapMode: Text.WordWrap
                color: Theme.text; font.pixelSize: 12; lineHeight: 1.3
                text: "Beta releases bring new features early, but they can have bugs. "
                      + "Once your panel installs a newer beta, it can't go back to an older stable version over the air — it will stay on the beta until a newer stable release comes out."
            }
            Flow {
                Layout.fillWidth: true; spacing: 6
                Pill {
                    text: "Switch to beta"; size: 11; implicitHeight: 24; selected: true
                    enabled: Store.panelOnline && !Store.updateBusy && !Store.panelChecking && !Store.channelSaving
                    onClicked: { betaPopup.close(); updatesCard.leftBeta = false; Store.setPanelChannel("beta"); }
                }
                Pill { text: "Cancel"; size: 11; implicitHeight: 24; flat: true; onClicked: betaPopup.close() }
            }
        }
    }
}
