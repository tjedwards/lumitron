import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Color picker: 16 presets plus hue / saturation / brightness (HSV) sliders whose tracks show the
// colors they lead to. openFor(label, rgb, done, allowNone) calls done([r, g, b]) (or done(null)
// when allowNone is true and the crossed-out swatch is chosen) on every preset click and slider
// release; the header swatch and hex follow a drag live. HSV rather than HSL: brightness scales
// all three LED channels together (the same color, dimmer) and saturation alone washes it out
// towards white, where HSL lightness would do both on one slider.
Popup {
    id: picker
    property string label: ""
    property var rgb: [255, 255, 255]
    property bool nullable: false         // show a crossed-out "Off" swatch; done(null) disables
    property bool isNone: false           // true while the crossed-out "Off" swatch is selected
    property real hue: 0                  // 0..360, kept while saturation or brightness is 0
    property real sat: 0                  // 0..1
    property real val: 1                  // 0..1
    property var done: null
    readonly property var presets: [[255, 0, 0], [255, 96, 0], [255, 140, 0], [255, 200, 0], [163, 230, 53], [0, 255, 0],
        [16, 185, 129], [0, 255, 255], [56, 189, 248], [59, 130, 246], [99, 102, 241], [168, 85, 247],
        [236, 72, 153], [244, 114, 182], [255, 255, 255], [148, 163, 184]]

    function hsvToRgb(h, s, v) {
        var f = (n) => {
            var k = (n + h / 60) % 6;
            return Math.round(255 * (v - v * s * Math.max(0, Math.min(k, 4 - k, 1))));
        };
        return [f(5), f(3), f(1)];
    }
    function setRgb(c) {                  // exact rgb (preset / open); the sliders follow it
        rgb = c;
        var r = c[0] / 255, g = c[1] / 255, b = c[2] / 255;
        var mx = Math.max(r, g, b), d = mx - Math.min(r, g, b);
        if (d > 0) {
            var h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
            hue = (h * 60 + 360) % 360;
        }
        if (mx > 0) sat = d / mx;
        val = mx;
    }
    function setHsv(h, s, v) { isNone = false; hue = h; sat = s; val = v; rgb = hsvToRgb(h, s, v); }
    function track(f) { return [0, 1, 2, 3, 4, 5, 6].map((i) => Theme.rgb(f(i / 6))); }   // 7 stops
    function openFor(name, c, cb, allowNone) {
        label = name;
        nullable = Boolean(allowNone);
        hue = 0; sat = 0; val = 1;
        if (nullable && !Array.isArray(c)) {
            isNone = true;
            setRgb([60, 120, 255]);
        } else {
            isNone = false;
            setRgb(Array.isArray(c) && c.length === 3 ? c.map((v) => Math.max(0, Math.min(255, Math.round(v)))) : [255, 255, 255]);
        }
        done = cb;
        open();
    }
    function commit() { keys.stop(); if (done) done(isNone ? null : rgb.slice()); }
    Timer { id: keys; interval: 160; onTriggered: picker.commit() }   // keyboard / wheel steps
    onClosed: if (keys.running) commit()

    anchors.centerIn: Overlay.overlay
    width: 268; padding: 14; modal: true; focus: true      // focus: Esc closes it
    Overlay.modal: Rectangle { color: "#66000000" }
    background: Rectangle { radius: 12; color: "#171C28"; border.color: "#2CFFFFFF" }

    // A slider over a gradient track; the handle shows the color it gives.
    component ColorSlider: RowLayout {
        id: cslider
        property string text
        property string shown
        property alias from: sl.from
        property alias to: sl.to
        property alias stepSize: sl.stepSize
        property alias value: sl.value
        property var stops: []            // 7 track colors, left to right (at 0, 1/6 .. 1)
        property color knob: "white"
        signal moved(real v)
        spacing: 8
        Text { text: cslider.text; color: Theme.dim; Layout.preferredWidth: 62; font.pixelSize: 11 }
        Slider {
            id: sl
            Layout.fillWidth: true; implicitHeight: 20
            onMoved: { cslider.moved(value); if (!pressed) keys.restart(); }
            onPressedChanged: if (!pressed) picker.commit()
            background: Rectangle {
                x: sl.leftPadding; y: sl.topPadding + (sl.availableHeight - height) / 2
                width: sl.availableWidth; height: 8; radius: 4
                border.color: "#22FFFFFF"
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0; color: cslider.stops[0] || "black" }
                    GradientStop { position: 1 / 6; color: cslider.stops[1] || "black" }
                    GradientStop { position: 2 / 6; color: cslider.stops[2] || "black" }
                    GradientStop { position: 3 / 6; color: cslider.stops[3] || "black" }
                    GradientStop { position: 4 / 6; color: cslider.stops[4] || "black" }
                    GradientStop { position: 5 / 6; color: cslider.stops[5] || "black" }
                    GradientStop { position: 1; color: cslider.stops[6] || "black" }
                }
            }
            handle: Rectangle {
                x: sl.leftPadding + sl.visualPosition * (sl.availableWidth - width)
                y: sl.topPadding + (sl.availableHeight - height) / 2
                implicitWidth: 14; implicitHeight: 14; radius: 7
                color: cslider.knob
                border { color: sl.pressed ? Theme.accentText : "#F8FAFC"; width: 2 }
            }
        }
        Text { text: cslider.shown; color: Theme.dim; font.pixelSize: 11; horizontalAlignment: Text.AlignRight; Layout.preferredWidth: 32 }
    }

    contentItem: ColumnLayout {
        spacing: 12
        RowLayout {
            spacing: 8
            Rectangle {
                width: 18; height: 18; radius: 5
                color: picker.isNone ? Theme.fill : Theme.rgb(picker.rgb)
                border.color: "#44FFFFFF"
                Item {
                    visible: picker.isNone
                    anchors { fill: parent; margins: 2 }
                    clip: true
                    Rectangle {
                        anchors.centerIn: parent
                        width: Math.sqrt(parent.width * parent.width + parent.height * parent.height)
                        height: 1.5; rotation: -45; color: Theme.err; antialiasing: true
                    }
                }
            }
            Text { text: picker.label; color: Theme.strong; Layout.fillWidth: true; font { pixelSize: 13; weight: Font.DemiBold } }
            Text {
                text: picker.isNone ? "Off"
                    : "#" + picker.rgb.map((v) => (v < 16 ? "0" : "") + v.toString(16).toUpperCase()).join("")
                color: Theme.dim; font { pixelSize: 11; family: "monospace" }
            }
        }
        Grid {
            columns: 8
            spacing: 6
            Layout.alignment: Qt.AlignHCenter
            Pill {
                visible: picker.nullable
                crossedOut: true
                radius: 5
                selected: picker.isNone
                tip: "Off"
                onClicked: { picker.isNone = true; picker.commit(); }
            }
            Repeater {
                model: picker.nullable ? picker.presets.slice(0, 15) : picker.presets
                Pill {
                    required property var modelData
                    rgb: modelData
                    radius: 5
                    selected: !picker.isNone && String(modelData) === String(picker.rgb)
                    onClicked: { picker.isNone = false; picker.setRgb(modelData); picker.commit(); }
                }
            }
        }
        Rectangle { Layout.fillWidth: true; height: 1; color: Theme.line }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 12
            opacity: picker.isNone ? 0.45 : 1
            ColorSlider {
                text: "Hue"; shown: Math.round(picker.hue) + "°"
                to: 360; stepSize: 1; value: picker.hue
                stops: picker.track((t) => picker.hsvToRgb(t * 360, 1, 1))
                knob: Theme.rgb(picker.hsvToRgb(picker.hue, 1, 1))
                onMoved: (v) => picker.setHsv(v, picker.sat, picker.val)
            }
            ColorSlider {
                text: "Saturation"; shown: Math.round(picker.sat * 100) + "%"
                to: 1; stepSize: 0.01; value: picker.sat
                stops: picker.track((t) => picker.hsvToRgb(picker.hue, t, Math.max(picker.val, 0.25)))
                knob: Theme.rgb(picker.rgb)
                onMoved: (v) => picker.setHsv(picker.hue, v, picker.val)
            }
            ColorSlider {
                text: "Brightness"; shown: Math.round(picker.val * 100) + "%"
                to: 1; stepSize: 0.01; value: picker.val
                stops: picker.track((t) => picker.hsvToRgb(picker.hue, picker.sat, t))
                knob: Theme.rgb(picker.rgb)
                onMoved: (v) => picker.setHsv(picker.hue, picker.sat, v)
            }
        }
    }
}
