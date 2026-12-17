import QtQuick
import QtQuick.Window

// Lumitron screen selector: a fullscreen, transparent overlay (shared body). Launched through a
// wrapper that makes it an overlay surface: ../../screen_overlay.qml (KDE layer-shell) or
// ../plain/screen_overlay.qml (plain always-on-top window, PySide6 host).
//   move            box follows the pointer (centred; clamped to the screen)
//   wheel           smooth size
//   Alt+wheel       size in whole multiples of the panel (1x = 1:1 physical pixels);
//                   in Pixel art mode with a detected art grid: whole art pixels per LED
//                   (or whole LEDs per art pixel), and the box snaps to the art grid
//   Shift+wheel     cycle sampler (box stays put)
//   Ctrl+wheel      contrast -8..+8 about mid-grey (box stays put)
//   left-click      still capture, close
//   right-click     live stream, close (box disappears, mirror continues)
//   Esc             cancel
// Everything drawn here stays OUTSIDE the capture rectangle so it never mirrors itself.
Window {
    id: win

    property int daemonPort: parsePortArg(Qt.application.arguments, 49152)
    function parsePortArg(args, dflt) {
        for (var i = 0; i < args.length; i++) {
            var a = String(args[i]);
            var raw = "";
            if (a === "--port" && i + 1 < args.length) raw = String(args[i + 1]);
            else if (a.indexOf("--port=") === 0) raw = a.substring(7);
            var n = raw ? parseInt(raw, 10) : NaN;
            if (n > 0 && n < 65536) return n;
        }
        return dflt;
    }

    // Panel geometry (refreshed from the daemon while open)
    property int cols: 21
    property int rows: 31

    readonly property real dpr: Screen.devicePixelRatio > 0 ? Screen.devicePixelRatio : 1.0
    // Real output pixels per logical px. Qt reports a rounded-up DPR under fractional
    // scaling (2.0 at 120 % instead of 1.2), so prefer the captured frame width.
    property real frameW: 0
    readonly property real pxScale: (frameW > 0 && width > 0) ? frameW / width : dpr
    readonly property real screenW: Math.round(width * pxScale)     // physical px
    readonly property real screenH: Math.round(height * pxScale)

    // Physical px per panel pixel; 1 = 1:1
    property real k: 0
    readonly property real kMax: Math.max(1, Math.min(screenW / cols, screenH / rows))
    readonly property real boxW: Math.round(cols * k)
    readonly property real boxH: Math.round(rows * k)

    // Box centre in physical px, plus pointer->centre offset (non-zero when re-selecting from the last box)
    property real cx: screenW / 2
    property real cy: screenH / 2
    property real offX: 0
    property real offY: 0
    property bool havePointer: false
    property bool fromLast: false
    property bool ready: false
    property bool committed: false

    // Pixel-art grid found by the worker around the box (stream px; 0 = none)
    property real gridPitch: 0
    property real gridPhX: 0
    property real gridPhY: 0
    property real snappedPitch: 0          // grid pitch k was last snapped to
    readonly property bool pixelMode: sampler === "pixel" || sampler === "outline"
    readonly property bool gridSnap: pixelMode && gridPitch > 0
    readonly property real gs: frameW > 0 ? screenW / frameW : 1.0   // stream px -> physical px
    readonly property real gP: gridPitch * gs
    function snapAxis(v, ph) {
        return gridSnap ? ph * gs + Math.round((v - ph * gs) / gP) * gP : v;
    }

    // Physical top-left, clamped so the whole box stays on screen (snapped to the art grid)
    readonly property real boxX: Math.max(0, Math.min(screenW - boxW, Math.round(snapAxis(cx - boxW / 2, gridPhX))))
    readonly property real boxY: Math.max(0, Math.min(screenH - boxH, Math.round(snapAxis(cy - boxH / 2, gridPhY))))

    property var samplers: ["linear", "detail", "sharp", "pixel", "outline"]
    property var samplerNames: ({
        "linear": "Smooth",
        "detail": "Detail",
        "sharp": "Sharp",
        "pixel": "Pixel art",
        "outline": "Pixel outline"
    })
    property var samplerHints: ({
        "linear": "linear-light average · general use",
        "detail": "keeps thin lines & texture · photos, text",
        "sharp": "average + light sharpen · photos",
        "pixel": "art-grid aware, majority colour · pixel art, icons",
        "outline": "art-grid aware, dark outlines win · outlined sprites"
    })

    // Shift+wheel needs ~2 notches and a short pause between switches (free-spinning wheels!)
    property real samplerAcc: 0
    property real lastSamplerSwitch: 0
    readonly property int samplerThreshold: 240
    readonly property int samplerCooldownMs: 350
    property int samplerIdx: 0
    readonly property string sampler: samplers[samplerIdx]

    property int contrast: 0
    readonly property int contrastSteps: 8

    property real wheelAcc: 0
    property bool rectDirty: false

    // KWin's capture-exclude script (screen.py KWIN_EXCLUDE_QML) sets excludeFromCapture on
    // this surface, so the overlay (frame, toast) never appears in the screencast no matter how
    // the box moves. KWin shows layer-shell surfaces with an empty caption, so it matches a
    // caption-less (or this title) class "qml" surface covering the whole output.
    title: "lumitron-screen-selector"
    width: Screen.width
    height: Screen.height
    color: "transparent"
    visible: true
    flags: Qt.FramelessWindowHint

    function post(payload, cb) {
        try {
            var xhr = new XMLHttpRequest();
            xhr.open("POST", "http://127.0.0.1:" + win.daemonPort + "/screen");
            xhr.setRequestHeader("Content-Type", "application/json");
            xhr.setRequestHeader("X-Lumitron", "screen-selector");
            xhr.onreadystatechange = function() {
                if (xhr.readyState === XMLHttpRequest.DONE && cb) cb(xhr.status, xhr.responseText);
            };
            xhr.send(JSON.stringify(payload));
        } catch (e) {
            console.warn("LG_C6_SCREEN:", e);
        }
    }

    function rectPayload(action) {
        return {
            action: action,
            x: boxX, y: boxY, w: boxW, h: boxH,
            sw: screenW, sh: screenH,
            lw: width, lh: height,
            k: k, sampler: sampler, contrast: contrast
        };
    }

    function defaultK() {
        // Smallest whole multiple that is comfortably visible (>= ~80 logical px wide)
        return Math.min(kMax, Math.max(1, Math.ceil(80 * pxScale / cols)));
    }

    function applyState(s) {
        if (!s) return;
        if (s.frame && s.frame[0] > 0 && s.frame[0] !== frameW) {
            // Keep the box centre in place while switching to the true pixel scale
            var lx = cx / pxScale, ly = cy / pxScale;
            frameW = s.frame[0];
            cx = lx * pxScale;
            cy = ly * pxScale;
            k = Math.min(Math.max(1, k), kMax);
            rectDirty = true;
        }
        if (s.panel) {
            var nc = s.panel.cols || cols;
            var nr = s.panel.rows || rows;
            if (nc !== cols || nr !== rows) {
                cols = nc;
                rows = nr;
                k = Math.min(k, kMax);
                rectDirty = true;
            }
        }
        var g = s.grid;
        var np = (g && g.pitch > 0) ? g.pitch : 0;
        if (np !== gridPitch || (g && (g.phase[0] !== gridPhX || g.phase[1] !== gridPhY))) {
            gridPitch = np;
            if (g && np > 0) {
                gridPhX = g.phase[0];
                gridPhY = g.phase[1];
            }
            if (gridSnap && (snappedPitch <= 0 || Math.abs(np - snappedPitch) / snappedPitch > 0.03)) {
                snapK();
            }
            rectDirty = true;
        }
        if (s.state && s.state !== "selecting" && ready && !committed) {
            Qt.quit();
        }
    }

    // Pixel-art sizes: n LEDs per art pixel (k = g/n >= 1) and m art pixels per LED (k = g*m)
    function gridLadder() {
        var out = [];
        for (var n = 8; n >= 2; n--) {
            if (gP / n >= 1) out.push(gP / n);
        }
        for (var m = 1; gP * m <= kMax + 1e-6; m++) out.push(gP * m);
        if (out.length === 0) out.push(Math.max(1, Math.min(kMax, gP)));
        return out;
    }

    function snapK() {
        if (!gridSnap) return;
        var L = gridLadder(), best = L[0];
        for (var i = 1; i < L.length; i++) {
            if (Math.abs(Math.log(L[i] / k)) < Math.abs(Math.log(best / k))) best = L[i];
        }
        snappedPitch = gridPitch;
        if (Math.abs(best - k) > 1e-6) {
            k = best;
            showToast(false);
        }
    }

    function init(s) {
        applyState(s);
        if (s && s.contrast !== undefined) contrast = s.contrast;
        var idx = samplers.indexOf(s && s.sampler ? s.sampler : "linear");
        samplerIdx = idx >= 0 ? idx : 0;
        if (s && s.start_rect && s.start_rect.w > 0) {
            // Re-select: start exactly where the live box was (rescaled if the screen size changed)
            var sx = screenW / (s.start_rect.sw || screenW);
            var sy = screenH / (s.start_rect.sh || screenH);
            k = Math.max(1, Math.min(kMax, (s.start_rect.w * sx) / cols));
            cx = (s.start_rect.x + s.start_rect.w / 2) * sx;
            cy = (s.start_rect.y + s.start_rect.h / 2) * sy;
            fromLast = true;
        } else {
            k = (s && s.k >= 1) ? Math.min(kMax, s.k) : defaultK();
        }
        ready = true;
        rectDirty = true;
        showToast(true);
    }

    function setK(nk) {
        nk = Math.max(1, Math.min(kMax, nk));
        if (Math.abs(nk - k) > 1e-6) {
            k = nk;
            rectDirty = true;
            showToast(false);
        }
    }

    function stepSize(notches, smooth) {
        if (smooth) {
            // ~4% per notch, but always at least one physical pixel of width
            var f = Math.pow(1.04, notches);
            var nk = k * f;
            var minStep = 1.0 / cols;
            if (Math.abs(nk - k) < minStep) nk = k + (notches > 0 ? minStep : -minStep);
            setK(nk);
        } else if (gridSnap) {
            var L = gridLadder(), i;
            if (notches > 0) {
                for (i = 0; i < L.length && L[i] <= k + 1e-6; i++) {}
                i = Math.min(L.length - 1, i + notches - 1);
            } else {
                for (i = L.length - 1; i >= 0 && L[i] >= k - 1e-6; i--) {}
                i = Math.max(0, i + notches + 1);
            }
            snappedPitch = gridPitch;
            setK(L[i]);
        } else {
            var base = notches > 0 ? Math.floor(k + 1e-6) : Math.ceil(k - 1e-6);
            setK(base + notches);
        }
    }

    function cycleSampler(dir) {
        samplerIdx = (samplerIdx + dir + samplers.length) % samplers.length;
        if (gridSnap) snapK();
        rectDirty = true;
        showToast(false, true);
    }

    function stepContrast(notches) {
        var nc = Math.max(-contrastSteps, Math.min(contrastSteps, contrast + notches));
        if (nc !== contrast) {
            contrast = nc;
            rectDirty = true;
        }
        showToast(false);
    }

    function contrastLabel() {
        return "Contrast " + (contrast > 0 ? "+" + contrast : (contrast < 0 ? "−" + (-contrast) : "0"));
    }

    function commit(action) {
        if (committed) return;
        committed = true;
        post(rectPayload(action), function() { Qt.quit(); });
        quitFallback.start();
    }

    function scaleLabel() {
        if (gridSnap) {
            var a = k / gP;
            if (a >= 0.995) {
                var ra = Math.round(a * 100) / 100;
                return (Math.abs(ra - Math.round(ra)) < 0.02 ? Math.round(ra) : ra.toFixed(2)) + " art px / LED";
            }
            var b = 1 / a;
            return (Math.abs(b - Math.round(b)) < 0.02 ? Math.round(b) : b.toFixed(2)) + " LEDs / art px";
        }
        var r = Math.round(k * 100) / 100;
        return (Math.abs(r - Math.round(r)) < 0.005 ? Math.round(r) : r.toFixed(2)) + "×"
            + (Math.abs(k - 1) < 1e-6 ? " (1:1)" : "");
    }

    property bool showHints: false
    // A sampler switch pins the toast until the box next moves (so its description can be read)
    property bool toastSticky: false
    function showToast(withHints, sticky) {
        showHints = withHints;
        if (sticky) toastSticky = true;
        toast.opacity = 1.0;
        if (toastSticky) {
            toastTimer.stop();
        } else {
            toastTimer.interval = withHints ? 3200 : 1400;
            toastTimer.restart();
        }
    }
    function unpinToast() {
        if (!toastSticky) return;
        toastSticky = false;
        toastTimer.interval = 600;
        toastTimer.restart();
    }

    Component.onCompleted: {
        var xhr = new XMLHttpRequest();
        xhr.open("GET", "http://127.0.0.1:" + win.daemonPort + "/screen");
        xhr.onreadystatechange = function() {
            if (xhr.readyState === XMLHttpRequest.DONE) {
                var s = null;
                try { s = JSON.parse(xhr.responseText); } catch (e) {}
                win.init(s);
            }
        };
        xhr.send();
    }

    // Throttled rect streaming to the daemon (~60 Hz, only when something changed)
    Timer {
        interval: 16
        repeat: true
        running: win.ready && !win.committed
        onTriggered: {
            if (win.rectDirty) {
                win.rectDirty = false;
                win.post(win.rectPayload("rect"), null);
            }
        }
    }

    // Pick up panel geometry discovered after we opened (and the art grid, quickly, in Pixel art mode)
    Timer {
        interval: win.pixelMode ? 200 : 1000
        repeat: true
        running: win.ready && !win.committed
        onTriggered: {
            var xhr = new XMLHttpRequest();
            xhr.open("GET", "http://127.0.0.1:" + win.daemonPort + "/screen");
            xhr.onreadystatechange = function() {
                if (xhr.readyState === XMLHttpRequest.DONE) {
                    try { win.applyState(JSON.parse(xhr.responseText)); } catch (e) {}
                }
            };
            xhr.send();
        }
    }

    Timer {
        id: quitFallback
        interval: 1200
        onTriggered: Qt.quit()
    }

    Timer {
        id: toastTimer
        interval: 1400
        onTriggered: toast.opacity = 0.0
    }

    Item {
        id: root
        anchors.fill: parent
        focus: true

        Keys.onPressed: function(event) {
            if (event.key === Qt.Key_Escape) {
                event.accepted = true;
                win.commit("cancel");
            }
        }

        MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            cursorShape: Qt.CrossCursor

            function track(mx, my) {
                var px = mx * win.pxScale;
                var py = my * win.pxScale;
                if (!win.havePointer) {
                    win.havePointer = true;
                    if (win.fromLast) {
                        win.offX = win.cx - px;
                        win.offY = win.cy - py;
                    }
                }
                var ncx = px + win.offX;
                var ncy = py + win.offY;
                if (ncx !== win.cx || ncy !== win.cy) {
                    win.cx = ncx;
                    win.cy = ncy;
                    win.rectDirty = true;
                    win.unpinToast();
                }
            }

            onPositionChanged: function(mouse) { track(mouse.x, mouse.y); }
            onEntered: track(mouseX, mouseY)

            onClicked: function(mouse) {
                if (!win.ready) return;
                win.commit(mouse.button === Qt.RightButton ? "stream" : "still");
            }

            onWheel: function(wheel) {
                // Qt/libinput may deliver Alt- or Shift-modified wheels on the horizontal axis
                var d = wheel.angleDelta.y !== 0 ? wheel.angleDelta.y : wheel.angleDelta.x;
                if (d === 0) return;
                wheel.accepted = true;
                if ((wheel.modifiers & Qt.ShiftModifier) && !(wheel.modifiers & Qt.ControlModifier)) {
                    var now = Date.now();
                    if (now - win.lastSamplerSwitch < win.samplerCooldownMs) {
                        win.samplerAcc = 0;          // swallow the tail of a fast spin
                        return;
                    }
                    win.samplerAcc += d;
                    if (Math.abs(win.samplerAcc) >= win.samplerThreshold) {
                        win.cycleSampler(win.samplerAcc > 0 ? 1 : -1);
                        win.samplerAcc = 0;
                        win.lastSamplerSwitch = now;
                    }
                    return;
                }
                win.wheelAcc += d;
                var notches = (win.wheelAcc > 0) ? Math.floor(win.wheelAcc / 120) : Math.ceil(win.wheelAcc / 120);
                if (notches === 0) return;
                win.wheelAcc -= notches * 120;
                if (wheel.modifiers & Qt.ControlModifier) {
                    win.stepContrast(notches);
                } else {
                    win.stepSize(notches, (wheel.modifiers & Qt.AltModifier) === 0);  // Alt = whole steps
                }
                wheel.accepted = true;
            }
        }

        // ---------------------------------------------------------------- box frame
        // Logical geometry of the capture rectangle; the frame sits 1 physical px outside it.
        readonly property real gap: 1 / win.pxScale
        readonly property real bx: win.boxX / win.pxScale
        readonly property real by: win.boxY / win.pxScale
        readonly property real bw: win.boxW / win.pxScale
        readonly property real bh: win.boxH / win.pxScale

        // Gently marching ants: black/white dashes read on any background. (A true XOR
        // frame isn't possible on Wayland: clients can't see the pixels beneath them.)
        // The overlay is also excluded from capture by KWin, so none of this reaches the panel.
        Canvas {
            id: ants
            visible: win.ready
            readonly property real pad: 3
            property real phase: 0
            x: root.bx - root.gap - pad
            y: root.by - root.gap - pad
            width: root.bw + 2 * (root.gap + pad)
            height: root.bh + 2 * (root.gap + pad)
            onWidthChanged: requestPaint()
            onHeightChanged: requestPaint()
            onPhaseChanged: requestPaint()
            onPaint: {
                var ctx = getContext("2d");
                ctx.clearRect(0, 0, width, height);
                var inset = 1.0;
                ctx.lineWidth = 2;
                ctx.setLineDash([]);
                ctx.strokeStyle = "#000000";
                ctx.strokeRect(inset, inset, width - 2 * inset, height - 2 * inset);
                ctx.setLineDash([3, 3]);            // in line-width units: 6 px dashes / gaps
                ctx.lineDashOffset = -phase;
                ctx.strokeStyle = "#FFFFFF";
                ctx.strokeRect(inset, inset, width - 2 * inset, height - 2 * inset);
            }
            Timer {
                interval: 110                      // gentle: ~9 px/s along the edge
                repeat: true
                running: ants.visible
                onTriggered: ants.phase = (ants.phase + 0.5) % 6
            }
        }

        // ---------------------------------------------------------------- toast
        Rectangle {
            id: toast
            opacity: 0.0
            visible: opacity > 0.01 && win.ready
            radius: 8
            color: "#E6111827"
            border.color: "#3338BDF8"
            border.width: 1
            width: toastCol.implicitWidth + 20
            height: toastCol.implicitHeight + 14

            Behavior on opacity { NumberAnimation { duration: 220 } }

            // Choose the first side with room: right, left, below, above (never covers the box)
            readonly property real margin: 12
            readonly property var place: {
                var bx = root.bx - root.gap - 3, by = root.by - root.gap - 3;
                var bw = root.bw + 2 * (root.gap + 3), bh = root.bh + 2 * (root.gap + 3);
                var w = width, h = height, m = margin, W = win.width, H = win.height;
                var midY = Math.max(4, Math.min(H - h - 4, by + bh / 2 - h / 2));
                var midX = Math.max(4, Math.min(W - w - 4, bx + bw / 2 - w / 2));
                if (bx + bw + m + w <= W - 4) return [bx + bw + m, midY];
                if (bx - m - w >= 4) return [bx - m - w, midY];
                if (by + bh + m + h <= H - 4) return [midX, by + bh + m];
                if (by - m - h >= 4) return [midX, by - m - h];
                return [4, 4];
            }
            x: place[0]
            y: place[1]

            Column {
                id: toastCol
                anchors.centerIn: parent
                spacing: 3
                Text {
                    text: win.samplerNames[win.sampler] + "  ·  " + win.scaleLabel()
                    color: "#E5E7EB"
                    font.pixelSize: 13
                    font.weight: Font.DemiBold
                }
                Text {
                    text: win.contrastLabel() + "  ·  " + win.cols + "×" + win.rows + " panel  ·  " + win.boxW + "×" + win.boxH + " px"
                    color: "#9CA3AF"
                    font.pixelSize: 11
                }
                Text {
                    text: win.pixelMode
                        ? (win.gridPitch > 0 ? "art grid " + win.gP.toFixed(1) + " px · snapped"
                                             : "no art grid found · colour vote")
                          + (win.sampler === "outline" ? " · dark outlines win" : " · majority colour")
                        : win.samplerHints[win.sampler]
                    color: "#9CA3AF"
                    font.pixelSize: 11
                }
                Text {
                    visible: win.showHints
                    text: "Wheel size · Alt whole steps · Shift sampler · Ctrl contrast\nLeft-click still · Right-click stream · Esc cancel"
                    color: "#7DD3FC"
                    font.pixelSize: 11
                    lineHeight: 1.15
                }
            }
        }
    }
}
