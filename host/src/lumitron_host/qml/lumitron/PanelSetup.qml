import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// "Set up panel" over USB: pick the port, see the board, choose its Wi-Fi (networks the panel itself sees) and
// timezone, then the daemon writes device.json, restarts the panel and pairs this PC (/lumitron/setup/*,
// panel_setup.py). The password goes out once in the apply request and is cleared from the field right after.
// A blank board (probe: board.blank, no MicroPython yet) is offered "Erase and install Lumitron" first
// (panel_install.py: download the release + MicroPython, flash, install), with its hardware settings required.
Popup {
    id: dlg
    parent: Overlay.overlay
    modal: true
    focus: true
    x: parent ? (parent.width - width) / 2 : 0
    y: parent ? Math.max(16, (parent.height - height) / 2) : 0
    width: Math.min(parent ? parent.width - 48 : 560, 560)
    height: Math.min(contentCol.implicitHeight + 2 * padding, parent ? parent.height - 32 : 620)
    padding: 20
    closePolicy: stage === "running" ? Popup.NoAutoClose : Popup.CloseOnEscape | Popup.CloseOnPressOutside
    background: Rectangle { radius: 14; color: Theme.card; border.color: Theme.line }

    property string stage: "ports"       // ports, probing, form, running, done, failed
    property var ports: []
    property string port: ""
    property var board: ({})
    property var networks: []
    property string ssid: ""
    property bool keepWifi: false
    property bool showPw: false
    property var job: ({})
    property string error: ""
    // Hardware (profile + power): off = keep the board's own settings
    property var hwInfo: ({})             // probe's "hardware": presets, profiles, min_usb_ma
    property bool hwEdit: false
    property string hwPreset: ""
    property bool hwExpert: false
    property string hwProfile: ""
    property bool sensing: false
    property bool beta: false             // blank board / full reset: install the beta channel instead of stable
    property bool reinstall: false        // full reset of an existing board to the latest signed firmware
    readonly property bool blank: board.blank === true
    readonly property bool isUnpaired: !blank && board.paired === false
    readonly property bool wifiConnected: board.wifi_connected === true
    readonly property bool hasValidTz: board.tz !== null && board.tz !== undefined && board.tz.offset_hours !== undefined
    property bool rbConfirm: false        // "Roll back panel": a second click confirms
    property bool rbBusy: false
    property string rbMessage: ""
    function rollback() {
        if (!rbConfirm) { rbConfirm = true; return; }
        rbConfirm = false; rbBusy = true; rbMessage = ""; error = "";
        Store.request("POST", "/lumitron/setup/rollback", { "port": port }, function(code, body) {
            rbBusy = false;
            if (code !== 200) { error = Store.errText(code, body); return; }
            rbMessage = body.rolled_back
                ? "Rolled back from " + (body.from || "?") + " to " + (body.to || "?") + ". The panel is restarting; automatic updates are paused until you update it by hand."
                : "There is no previous version on this panel. Automatic updates are paused until you update it by hand.";
        });
    }
    readonly property var hwPresets: Array.isArray(hwInfo.presets) ? hwInfo.presets : []
    readonly property var curPower: Store.obj(board.power)
    readonly property var sense: Store.obj(board.sense)
    readonly property string powerText: curPower.sense_pin !== undefined
        ? "Molex sense on GP" + curPower.sense_pin + ", USB " + (curPower.usb_total_ma || 900) + " mA"
        : curPower.rail_default === "main" ? "own supply, " + (curPower.main_total_ma || 2500) + " mA"
        : Object.keys(curPower).length ? "USB only, " + (curPower.usb_total_ma || 900) + " mA"
        : "no power settings (runs on the USB budget)"
    function presetFor(power) {
        var p = Store.obj(power);
        for (var i = 0; i < hwPresets.length; i++)
            if (JSON.stringify(hwPresets[i].power) === JSON.stringify(p)) return hwPresets[i].id;
        return "";
    }
    function choosePreset(id) {
        hwPreset = id;
        var pr = hwPresets.find((x) => x.id === id);
        if (!pr) return;
        var pw = pr.power;
        senseField.text = pw.sense_pin !== undefined ? String(pw.sense_pin) : "";
        usbField.text = String(pw.usb_total_ma || 650);
        mainField.text = String(pw.main_total_ma || 2500);
        railMain.checked = pw.rail_default === "main";
    }
    function hardwareRequest() {
        var pw = {};
        if (senseField.text.trim() !== "") pw.sense_pin = Number(senseField.text);
        if (railMain.checked) { pw.rail_default = "main"; pw.main_total_ma = Number(mainField.text); }
        else {
            pw.usb_total_ma = Number(usbField.text);
            if (senseField.text.trim() === "") pw.rail_default = "usb";
        }
        return { "profile": hwProfile, "power": pw };
    }
    // Re-read the Molex sense pin (the panel restarts after each read): unplug the Molex and check again.
    function checkSense() {
        sensing = true;
        Store.request("POST", "/lumitron/setup/probe", { "port": port, "scan": false }, function(code, body) {
            sensing = false;
            if (code !== 200) { error = Store.errText(code, body); return; }
            var b = Store.obj(body.board);
            var cur = Object.assign({}, board); cur.sense = b.sense; board = cur;
        });
    }
    // the board's Wi-Fi: its "wifi" entry and/or its list of known networks (names only)
    readonly property var knownNets: Array.isArray(board.wifi_networks) ? board.wifi_networks : []
    readonly property bool hasWifi: Boolean(board.wifi_ssid) || knownNets.length > 0
    readonly property string wifiText: board.wifi_ssid
        ? "Wi-Fi “" + board.wifi_ssid + "”" + (knownNets.length > 1 ? " + " + (knownNets.length - 1) + " more" : "")
        : knownNets.length === 1 ? "Wi-Fi “" + knownNets[0] + "”"
        : knownNets.length > 1 ? knownNets.length + " known Wi-Fi networks" : "no Wi-Fi yet"
    readonly property var stepNames: ({ "release": "Download Lumitron", "image": "Download MicroPython",
        "flash": "Erase and flash the board", "install": "Install Lumitron on the board", "connect": "Connect over USB", "check": "Check the panel",
        "wifi": "Try the Wi-Fi on the panel", "write": "Save the settings on the panel", "save": "Save the pairing on this PC",
        "reboot": "Restart the panel", "find": "Find the panel on the network", "pair": "Pair" })

    function openSetup() { stage = "ports"; error = ""; board = ({}); networks = []; job = ({}); showPw = false; reinstall = false; open(); loadPorts(); }
    function loadPorts() {
        Store.request("GET", "/lumitron/setup/ports", null, function(code, body) {
            if (code !== 200) { error = Store.errText(code, body); return; }
            ports = body.ports || [];
            var esp = ports.filter((p) => p.espressif);
            if (esp.length === 1) port = esp[0].device;
            else if (!ports.some((p) => p.device === port)) port = "";
        });
    }
    function probe() {
        stage = "probing"; error = "";
        Store.request("POST", "/lumitron/setup/probe", { "port": port }, function(code, body) {
            if (code !== 200) { error = Store.errText(code, body); stage = "ports"; return; }
            board = body.board || {}; networks = body.networks || [];
            hwInfo = body.hardware || {}; hwEdit = board.blank === true; hwExpert = false; rbConfirm = false; rbMessage = "";
            beta = false; reinstall = false; showPw = false;
            hwProfile = board.profile || "21x32";
            var cur = presetFor(board.power);
            choosePreset(cur || "box-a");
            if (!cur && board.power) {   // a custom setup: show its numbers as they are
                // (not `var pw`: it is hoisted and would hide the password field's id `pw` below)
                var cp = Store.obj(board.power);
                senseField.text = cp.sense_pin !== undefined ? String(cp.sense_pin) : "";
                if (cp.usb_total_ma) usbField.text = String(cp.usb_total_ma);
                if (cp.main_total_ma) mainField.text = String(cp.main_total_ma);
                railMain.checked = cp.rail_default === "main";
                hwPreset = "";
            }
            ssid = board.wifi_ssid || (networks.length ? networks[0].ssid : "");
            // If the panel already has Wi-Fi saved, keep it by default so the user can simply pair
            var _known = Array.isArray(board.wifi_networks) ? board.wifi_networks : [];
            keepWifi = Boolean(board.wifi_ssid) || _known.length > 0;
            var tz = Store.obj(board.tz);
            var guess = pcTz();
            tzField.text = String(tz.offset_hours !== undefined ? tz.offset_hours : guess[0]);
            dstSwitch.checked = tz.us_dst !== undefined ? Boolean(tz.us_dst) : guess[1];
            pw.text = "";
            stage = "form";
        });
    }
    // This PC's standard UTC offset and whether it follows the US daylight saving dates.
    function pcTz() {
        var y = new Date().getFullYear();
        var off = (m, d) => -new Date(y, m, d, 12).getTimezoneOffset() / 60;
        var std = Math.min(off(0, 15), off(6, 15));
        var sunday = (m, n) => { var d = new Date(y, m, 1).getDay(); return 1 + (7 - d) % 7 + 7 * (n - 1); };
        var ms = sunday(2, 2), ns = sunday(10, 1);
        var us = off(2, ms - 1) === std && off(2, ms + 1) > std && off(10, ns - 1) > std && off(10, ns + 1) === std;
        return [std, us];
    }
    function enterReinstall() {
        reinstall = true;
        keepWifi = false;
        hwEdit = true;
        rbConfirm = false; rbMessage = ""; error = "";
    }
    function cancelReinstall() {
        reinstall = false;
        keepWifi = hasWifi;
        hwEdit = false;
        error = "";
    }
    function pairNow() {
        error = "";
        var req = { "port": port };
        if (!hasValidTz) {
            var tzOffset = Number(tzField.text);
            if (tzField.text.trim() !== "" && !isNaN(tzOffset) && isFinite(tzOffset)) {
                req.tz_offset = tzOffset;
                req.us_dst = dstSwitch.checked;
            }
        }
        pw.text = ""; showPw = false;
        stage = "running"; job = ({});
        Store.request("POST", "/lumitron/setup/apply", req, function(code, body) {
            if (code !== 202) { error = Store.errText(code, body); stage = "form"; return; }
            job = body; poller.start();
        });
    }
    function apply() {
        error = "";
        var tzOffset = Number(tzField.text);
        if (tzField.text.trim() === "" || isNaN(tzOffset) || !isFinite(tzOffset)) {
            error = "Timezone offset must be a number of hours (e.g. -6 or 5.5).";
            return;
        }
        var req = { "port": port, "tz_offset": tzOffset, "us_dst": dstSwitch.checked };
        if (!keepWifi) { req.ssid = ssid; req.password = pw.text; }
        if (hwEdit || blank || reinstall) req.hardware = hardwareRequest();
        if (blank) { req.install = true; req.channel = beta ? "beta" : "stable"; }
        else if (reinstall) { req.reinstall = true; req.channel = beta ? "beta" : "stable"; }
        pw.text = ""; showPw = false;
        stage = "running"; job = ({});
        Store.request("POST", "/lumitron/setup/apply", req, function(code, body) {
            if (code !== 202) { error = Store.errText(code, body); stage = "form"; return; }
            job = body; poller.start();
        });
    }
    function retryPair() {
        stage = "running"; error = "";
        Store.request("POST", "/lumitron/setup/pair", {}, function(code, body) {
            if (code !== 202) { error = Store.errText(code, body); stage = "failed"; return; }
            job = body; poller.start();
        });
    }
    Timer {
        id: poller; interval: 800; repeat: true
        onTriggered: Store.request("GET", "/lumitron/setup/status", null, function(code, body) {
            if (code !== 200 || !body) return;
            dlg.job = body;
            if (body.state === "done" || body.state === "failed") {
                poller.stop(); dlg.error = body.error || ""; dlg.stage = body.state; Store.poll();
            }
        })
    }
    onClosed: { pw.text = ""; showPw = false; poller.stop(); }

    contentItem: ScrollView {
        clip: true
        contentWidth: availableWidth
        ColumnLayout {
            id: contentCol
            width: parent.width
            spacing: 12
        RowLayout {
            Layout.fillWidth: true
            SectionLabel { text: "Set up panel over USB"; Layout.fillWidth: true }
            Pill { text: "Close"; flat: true; size: 11; visible: dlg.stage !== "running"; onClicked: dlg.close() }
        }

        // 1. port
        ColumnLayout {
            visible: dlg.stage === "ports" || dlg.stage === "probing"
            spacing: 8
            Hint { text: "Plug the panel into this PC with a USB data cable. Its lights pause while it's being set up." }
            Flow {
                Layout.fillWidth: true; spacing: 6
                Repeater {
                    model: dlg.ports
                    Pill {
                        text: modelData.device + (modelData.espressif ? "  · Lumitron" : "  · " + modelData.description)
                        selected: dlg.port === modelData.device
                        onClicked: dlg.port = modelData.device
                    }
                }
                Pill { text: "Refresh"; flat: true; onClicked: dlg.loadPorts() }
            }
            Text { visible: dlg.ports.length === 0; text: "No USB serial port found."; color: Theme.dim; font.pixelSize: 12 }
            Pill {
                text: dlg.stage === "probing" ? "Connecting…" : "Connect"
                enabled: dlg.port !== "" && dlg.stage === "ports"; selected: enabled
                onClicked: dlg.probe()
            }
        }

        // 2. form
        ColumnLayout {
            visible: dlg.stage === "form"
            spacing: 10
            Text {
                visible: !dlg.blank
                Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.text; font.pixelSize: 12
                text: "Panel " + (dlg.board.device_id || "?") + " · firmware " + (dlg.board.version || "?")
                      + (dlg.wifiConnected ? " · Wi-Fi connected" + (dlg.board.wifi_ip ? " (" + dlg.board.wifi_ip + ")" : "") : "")
                      + " · " + dlg.wifiText
            }
            // Connected device that isn't paired with this PC yet
            Rectangle {
                visible: !dlg.blank && !dlg.reinstall && dlg.board.supports_setup !== false && dlg.isUnpaired
                Layout.fillWidth: true
                implicitHeight: pairNoticeRow.implicitHeight + 16
                radius: 8; color: "#24F59E0B"; border.color: "#55F59E0B"
                RowLayout {
                    id: pairNoticeRow
                    anchors { fill: parent; leftMargin: 12; rightMargin: 12; topMargin: 8; bottomMargin: 8 }
                    spacing: 10
                    Text {
                        Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.warn; font.pixelSize: 12
                        text: dlg.wifiConnected
                            ? "This panel is connected to Wi-Fi" + (dlg.board.wifi_ip ? " (" + dlg.board.wifi_ip + ")" : "")
                              + ", but it needs to be paired with this PC."
                            : dlg.hasWifi
                            ? "This panel is connected over USB and already has Wi-Fi saved, but it needs to be paired with this PC."
                            : "This panel is connected over USB, but it needs to be paired with this PC."
                    }
                    Pill {
                        visible: dlg.hasWifi
                        text: "Pair now"; size: 11; selected: true
                        onClicked: dlg.pairNow()
                    }
                }
            }
            // Full reset warning + channel choice
            Rectangle {
                visible: dlg.reinstall
                Layout.fillWidth: true
                implicitHeight: resetNoticeCol.implicitHeight + 16
                radius: 8; color: "#24F87171"; border.color: "#55F87171"
                ColumnLayout {
                    id: resetNoticeCol
                    anchors { fill: parent; leftMargin: 12; rightMargin: 12; topMargin: 8; bottomMargin: 8 }
                    spacing: 8
                    Text {
                        Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.errText; font.pixelSize: 12
                        text: "Full reset downloads the latest signed Lumitron firmware, erases all files and settings on this panel "
                              + "(saved scenes, Wi-Fi, and previous firmware slots), installs a fresh copy, and sets it up below. "
                              + "Keep the board plugged in until it finishes."
                    }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 8
                        ToggleSwitch {
                            text: "Install the beta channel (newer, less tested)"
                            checked: dlg.beta; onToggled: (next) => dlg.beta = next
                        }
                        Item { Layout.fillWidth: true }
                        Pill { text: "Cancel full reset"; size: 11; flat: true; onClicked: dlg.cancelReinstall() }
                    }
                }
            }
            // A new board: Lumitron gets installed first
            Text {
                visible: dlg.blank
                Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.text; font.pixelSize: 12
                text: "This board (USB " + (dlg.board.usb_id || "?") + ") has no Lumitron firmware yet. Setup downloads "
                      + "Lumitron and MicroPython (about 2 MB), erases the board and installs them, then saves the "
                      + "settings below. It takes a few minutes; keep the board plugged in."
            }
            ToggleSwitch {
                visible: dlg.blank; text: "Install the beta channel (newer, less tested)"
                checked: dlg.beta; onToggled: (next) => dlg.beta = next
            }
            Text {
                visible: !dlg.blank && !dlg.reinstall && dlg.board.supports_setup === false
                Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.errText; font.pixelSize: 12
                text: "This panel's firmware predates USB setup (or is incomplete). Let it update first, or use Full reset below to install the latest firmware."
            }
            ToggleSwitch {
                visible: dlg.hasWifi && !dlg.reinstall; text: "Keep the panel's Wi-Fi"
                checked: dlg.keepWifi; onToggled: (next) => dlg.keepWifi = next
            }
            ColumnLayout {
                visible: !dlg.keepWifi
                spacing: 6
                Caption { text: dlg.blank ? "Network (2.4 GHz)" : "Network (2.4 GHz networks the panel can see)" }
                Flow {
                    Layout.fillWidth: true; spacing: 6
                    Repeater {
                        model: dlg.networks.slice(0, 12)
                        Pill {
                            text: modelData.ssid + (modelData.secure ? "" : " (open)")
                            selected: dlg.ssid === modelData.ssid; onClicked: dlg.ssid = modelData.ssid
                        }
                    }
                }
                TextField {
                    Layout.fillWidth: true; placeholderText: "Network name"; text: dlg.ssid
                    onTextEdited: dlg.ssid = text
                }
                RowLayout {
                    Layout.fillWidth: true; spacing: 6
                    TextField {
                        id: pw
                        Layout.fillWidth: true; placeholderText: "Wi-Fi password (empty for an open network)"
                        echoMode: dlg.showPw ? TextInput.Normal : TextInput.Password
                        inputMethodHints: Qt.ImhSensitiveData | Qt.ImhNoPredictiveText
                    }
                    Pill {
                        text: dlg.showPw ? "Hide" : "Show"; size: 11; flat: true
                        tip: dlg.showPw ? "Hide the Wi-Fi password" : "Show the Wi-Fi password"
                        onClicked: dlg.showPw = !dlg.showPw
                    }
                }
            }
            Caption { text: "Timezone (standard time, hours from UTC)" }
            RowLayout {
                spacing: 12
                TextField { id: tzField; implicitWidth: 80; validator: DoubleValidator { bottom: -12; top: 14; locale: "C" } }
                ToggleSwitch { id: dstSwitch; text: "US daylight saving"; onToggled: (next) => checked = next }
            }
            // Hardware: what the box is built like (profile + power). Off = keep the board's own settings.
            Text {
                visible: !dlg.blank && !dlg.reinstall
                Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.dim; font.pixelSize: 11
                text: "Hardware: " + (dlg.board.profile || "?") + " · " + dlg.powerText
                      + (dlg.sense.pin !== undefined ? " · Molex power " + (dlg.sense.high ? "detected" : "not detected")
                         + " on GP" + dlg.sense.pin + (dlg.sense.configured ? "" : " (not configured)") : "")
            }
            ToggleSwitch {
                visible: !dlg.blank && !dlg.reinstall
                text: "Change hardware settings"
                checked: dlg.hwEdit; onToggled: (next) => dlg.hwEdit = next
            }
            // A new board or full reset: ask/confirm panel size up front (columns x LEDs per column, as on the panel's label)
            Caption { visible: dlg.blank || dlg.reinstall; text: "Panel size (columns x rows)" }
            Flow {
                visible: dlg.blank || dlg.reinstall
                Layout.fillWidth: true; spacing: 6
                Repeater {
                    model: dlg.hwInfo.profiles || []
                    Pill { text: modelData; selected: dlg.hwProfile === modelData; onClicked: dlg.hwProfile = modelData }
                }
            }
            ColumnLayout {
                visible: dlg.hwEdit
                spacing: 6
                Caption { text: "How is this panel powered?" }
                Flow {
                    Layout.fillWidth: true; spacing: 6
                    Repeater {
                        model: dlg.hwPresets
                        Pill { text: modelData.label; selected: dlg.hwPreset === modelData.id; onClicked: dlg.choosePreset(modelData.id) }
                    }
                }
                Text {
                    Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.faint; font.pixelSize: 11
                    text: (dlg.hwPresets.find((x) => x.id === dlg.hwPreset) || { "detail": "Custom settings." }).detail
                }
                RowLayout {
                    visible: senseField.text.trim() !== ""
                    spacing: 8
                    Text {
                        Layout.fillWidth: true; wrapMode: Text.WordWrap; font.pixelSize: 12
                        color: dlg.sense.high ? Theme.ok : Theme.warn
                        text: dlg.sense.pin === undefined ? "Molex sense: no reading yet"
                            : "Molex power " + (dlg.sense.high ? "detected" : "not detected") + " on GP" + dlg.sense.pin
                              + ". Unplug the Molex and check again: it should change."
                    }
                    Pill { text: dlg.sensing ? "Checking…" : "Check again"; size: 11; enabled: !dlg.sensing; onClicked: dlg.checkSense() }
                }
                ToggleSwitch { text: "Expert settings"; checked: dlg.hwExpert; onToggled: (next) => dlg.hwExpert = next }
                GridLayout {
                    visible: dlg.hwExpert
                    columns: 2; columnSpacing: 12; rowSpacing: 6
                    Caption { text: "Panel size" }
                    Flow {
                        Layout.fillWidth: true; spacing: 6
                        Repeater {
                            model: dlg.hwInfo.profiles || []
                            Pill { text: modelData; size: 11; selected: dlg.hwProfile === modelData; onClicked: dlg.hwProfile = modelData }
                        }
                    }
                    Caption { text: "Molex sense GPIO (empty = none)" }
                    TextField { id: senseField; implicitWidth: 80; validator: IntValidator { bottom: 0; top: 48 }
                        onTextEdited: dlg.hwPreset = "" }
                    Caption { text: "Own supply, no USB fallback" }
                    ToggleSwitch { id: railMain; text: ""; onToggled: (next) => { checked = next; dlg.hwPreset = ""; } }
                    Caption { text: railMain.checked ? "Supply current (mA)" : "USB current (mA, min " + ((dlg.hwInfo.min_usb_ma || {})[dlg.hwProfile] || 650) + ")" }
                    TextField {
                        id: usbField; visible: !railMain.checked; implicitWidth: 80
                        validator: IntValidator { bottom: (dlg.hwInfo.min_usb_ma || {})[dlg.hwProfile] || 650; top: 3000 }
                        onTextEdited: dlg.hwPreset = ""
                    }
                    TextField {
                        id: mainField; visible: railMain.checked; implicitWidth: 80
                        validator: IntValidator { bottom: 500; top: 20000 }
                        onTextEdited: dlg.hwPreset = ""
                    }
                }
            }
            Pill {
                text: dlg.blank ? "Erase and install Lumitron"
                    : dlg.reinstall ? "Erase and install latest firmware"
                    : (dlg.keepWifi && !dlg.hwEdit && dlg.isUnpaired) ? "Pair with this PC"
                    : "Save and restart panel"
                selected: enabled
                enabled: (dlg.board.supports_setup === true || dlg.blank || dlg.reinstall) && tzField.acceptableInput
                    && (dlg.keepWifi || dlg.ssid !== "")
                    && (!dlg.hwEdit || (railMain.checked ? mainField.acceptableInput : usbField.acceptableInput)
                        && (senseField.text.trim() === "" || senseField.acceptableInput))
                onClicked: dlg.apply()
            }
            // Recovery: rollback (what BOOT does at power-on) or full reset to latest firmware
            Flow {
                visible: !dlg.blank && !dlg.reinstall
                Layout.fillWidth: true; spacing: 8
                Pill {
                    text: dlg.rbBusy ? "Rolling back…" : dlg.rbConfirm ? "Click again to roll back" : "Roll back to the previous firmware"
                    size: 11; flat: !dlg.rbConfirm; enabled: !dlg.rbBusy && dlg.board.slot !== null && dlg.board.slot !== undefined
                    onClicked: dlg.rollback()
                }
                Pill { visible: dlg.rbConfirm; text: "Cancel"; size: 11; flat: true; onClicked: dlg.rbConfirm = false }
                Pill {
                    visible: !dlg.rbConfirm
                    text: "Full reset to latest firmware…"
                    size: 11; flat: dlg.board.supports_setup !== false; selected: dlg.board.supports_setup === false
                    enabled: !dlg.rbBusy
                    onClicked: dlg.enterReinstall()
                }
            }
            Text {
                visible: !dlg.reinstall && (dlg.rbConfirm || dlg.rbMessage !== "")
                Layout.fillWidth: true; wrapMode: Text.WordWrap; font.pixelSize: 11
                color: dlg.rbMessage !== "" ? Theme.ok : Theme.warn
                text: dlg.rbMessage !== "" ? dlg.rbMessage
                    : "Only after an update that misbehaves: the panel goes back to the version before it and pauses automatic updates."
            }
        }

        // 3. progress
        ColumnLayout {
            visible: dlg.stage === "running" || dlg.stage === "done" || dlg.stage === "failed"
            spacing: 4
            Repeater {
                model: dlg.job.steps || []
                RowLayout {
                    spacing: 8
                    Text {
                        text: modelData.state === "done" ? "✓" : modelData.state === "failed" ? "✕"
                            : modelData.state === "skipped" ? "–" : "…"
                        color: modelData.state === "done" ? Theme.ok : modelData.state === "failed" ? Theme.err : Theme.dim
                        font.pixelSize: 13; Layout.preferredWidth: 14
                    }
                    Text { text: dlg.stepNames[modelData.name] || modelData.name; color: Theme.text; font.pixelSize: 12 }
                    Text {
                        text: modelData.detail || ""; color: Theme.faint; font.pixelSize: 11
                        elide: Text.ElideRight; Layout.fillWidth: true
                    }
                }
            }
            Text {
                visible: dlg.stage === "done"; color: Theme.ok; font.pixelSize: 12
                text: "Done: the panel is set up and paired with this PC."
            }
            RowLayout {
                visible: dlg.stage === "failed"
                spacing: 6
                Pill { text: "Back"; onClicked: dlg.stage = dlg.board.device_id ? "form" : "ports" }
                Pill {
                    visible: (dlg.job.steps || []).some((s) => s.name === "save" && s.state === "done")
                    text: "Look for the panel again"; onClicked: dlg.retryPair()
                }
            }
        }

        Text {
            visible: dlg.error !== ""
            Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.errText; font.pixelSize: 12; text: dlg.error
        }
        }
    }

    component Caption: Text { color: Theme.dim; font { pixelSize: 11; weight: Font.Medium } }
}
