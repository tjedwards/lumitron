import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// "Set up panel" over USB: pick the port, see the board, choose its Wi-Fi (networks the panel itself sees) and
// timezone, then the daemon writes device.json, restarts the panel and pairs this PC (/lumitron/setup/*,
// panel_setup.py). The password goes out once in the apply request and is cleared from the field right after.
Popup {
    id: dlg
    parent: Overlay.overlay
    modal: true
    focus: true
    x: parent ? (parent.width - width) / 2 : 0
    y: parent ? Math.max(16, (parent.height - height) / 2) : 0
    width: Math.min(parent ? parent.width - 48 : 560, 560)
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
    property var job: ({})
    property string error: ""
    // the board's Wi-Fi: its "wifi" entry and/or its list of known networks (names only)
    readonly property var knownNets: Array.isArray(board.wifi_networks) ? board.wifi_networks : []
    readonly property bool hasWifi: Boolean(board.wifi_ssid) || knownNets.length > 0
    readonly property string wifiText: board.wifi_ssid
        ? "Wi-Fi “" + board.wifi_ssid + "”" + (knownNets.length > 1 ? " + " + (knownNets.length - 1) + " more" : "")
        : knownNets.length === 1 ? "Wi-Fi “" + knownNets[0] + "”"
        : knownNets.length > 1 ? knownNets.length + " known Wi-Fi networks" : "no Wi-Fi yet"
    readonly property var stepNames: ({ "connect": "Connect over USB", "check": "Check the panel",
        "wifi": "Try the Wi-Fi on the panel", "write": "Save the settings on the panel", "save": "Save the pairing on this PC",
        "reboot": "Restart the panel", "find": "Find the panel on the network", "pair": "Pair" })

    function openSetup() { stage = "ports"; error = ""; board = ({}); networks = []; job = ({}); open(); loadPorts(); }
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
            ssid = board.wifi_ssid || (networks.length ? networks[0].ssid : "");
            // only pairing needed (the app already sees this panel on the network): keep its Wi-Fi
            keepWifi = hasWifi && Boolean(board.device_id) && Store.st.device_id === board.device_id;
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
    function apply() {
        error = "";
        var tzOffset = Number(tzField.text);
        if (tzField.text.trim() === "" || isNaN(tzOffset) || !isFinite(tzOffset)) {
            error = "Timezone offset must be a number of hours (e.g. -6 or 5.5).";
            return;
        }
        var req = { "port": port, "tz_offset": tzOffset, "us_dst": dstSwitch.checked };
        if (!keepWifi) { req.ssid = ssid; req.password = pw.text; }
        pw.text = "";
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
    onClosed: { pw.text = ""; poller.stop(); }

    contentItem: ColumnLayout {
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
                Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.text; font.pixelSize: 12
                text: "Panel " + (dlg.board.device_id || "?") + " · firmware " + (dlg.board.version || "?")
                      + " · " + dlg.wifiText
            }
            Text {
                visible: dlg.board.supports_setup === false
                Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.errText; font.pixelSize: 12
                text: "This panel's firmware predates USB setup. Let it update first."
            }
            ToggleSwitch {
                visible: dlg.hasWifi; text: "Keep the panel's Wi-Fi"
                checked: dlg.keepWifi; onToggled: (next) => dlg.keepWifi = next
            }
            ColumnLayout {
                visible: !dlg.keepWifi
                spacing: 6
                Caption { text: "Network (2.4 GHz networks the panel can see)" }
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
                TextField {
                    id: pw
                    Layout.fillWidth: true; placeholderText: "Wi-Fi password (empty for an open network)"
                    echoMode: TextInput.Password; inputMethodHints: Qt.ImhSensitiveData | Qt.ImhNoPredictiveText
                }
            }
            Caption { text: "Timezone (standard time, hours from UTC)" }
            RowLayout {
                spacing: 12
                TextField { id: tzField; implicitWidth: 80; validator: DoubleValidator { bottom: -12; top: 14; locale: "C" } }
                ToggleSwitch { id: dstSwitch; text: "US daylight saving"; onToggled: (next) => checked = next }
            }
            Pill {
                text: "Save and restart panel"; selected: enabled
                enabled: dlg.board.supports_setup === true && tzField.acceptableInput && (dlg.keepWifi || dlg.ssid !== "")
                onClicked: dlg.apply()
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

    component Caption: Text { color: Theme.dim; font { pixelSize: 11; weight: Font.Medium } }
}
