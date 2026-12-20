import QtQuick
import QtQuick.Layouts

// A small line chart of the panel's last 24 h (Settings > Panel health). `points`: [[time s, value or null], ...];
// gaps (null, or more than 3 steps apart) break the line. `limits`: [{ "value", "color" }] dashed lines;
// `markers`: times (s) drawn as thin red ticks (the panel's unexpected restarts).
ColumnLayout {
    id: chart
    property string title: ""
    property string unit: ""
    property var points: []
    property var limits: []
    property var markers: []
    property real tMin: 0
    property real tMax: 1
    property real step: 300
    property color color: Theme.accent
    property real floor: NaN       // keep this in range (e.g. 0), else the data and limits set the scale
    spacing: 4
    Layout.fillWidth: true

    readonly property var values: points.map(p => p[1]).filter(v => typeof v === "number")
    readonly property var latest: values.length ? values[values.length - 1] : null
    readonly property real vLo: {
        var all = values.concat(limits.map(l => l.value));
        if (!isNaN(floor)) all.push(floor);
        return all.length ? Math.min.apply(null, all) : 0;
    }
    readonly property real vHi: {
        var all = values.concat(limits.map(l => l.value));
        var hi = all.length ? Math.max.apply(null, all) : 1;
        return hi > vLo ? hi : vLo + 1;
    }

    RowLayout {
        Layout.fillWidth: true
        Text { text: chart.title; color: Theme.dim; font.pixelSize: 11 }
        Item { Layout.fillWidth: true }
        Text {
            text: chart.latest === null ? "no data yet"
                : "now " + chart.latest + " " + chart.unit + "  \u00b7  range " + Math.min.apply(null, chart.values)
                  + "\u2013" + Math.max.apply(null, chart.values) + " " + chart.unit
            color: Theme.faint; font.pixelSize: 11
        }
    }
    Canvas {
        id: canvas
        Layout.fillWidth: true
        Layout.preferredHeight: 54
        onWidthChanged: requestPaint()
        Connections {
            target: chart
            function onPointsChanged() { canvas.requestPaint(); }
            function onMarkersChanged() { canvas.requestPaint(); }
            function onTMaxChanged() { canvas.requestPaint(); }
        }
        onPaint: {
            var ctx = getContext("2d");
            ctx.reset();
            var w = width, h = height, pad = 3;
            var span = Math.max(1, chart.tMax - chart.tMin);
            var x = function(t) { return (t - chart.tMin) / span * w; };
            var y = function(v) { return h - pad - (v - chart.vLo) / (chart.vHi - chart.vLo) * (h - 2 * pad); };
            ctx.fillStyle = Theme.fill;
            ctx.fillRect(0, 0, w, h);
            for (var m = 0; m < chart.markers.length; m++) {   // restarts
                ctx.fillStyle = Theme.err;
                ctx.globalAlpha = 0.55;
                ctx.fillRect(Math.round(x(chart.markers[m])) - 0.5, 0, 1, h);
            }
            ctx.globalAlpha = 1;
            for (var l = 0; l < chart.limits.length; l++) {    // thresholds
                ctx.strokeStyle = chart.limits[l].color;
                ctx.lineWidth = 1;
                ctx.setLineDash([3, 3]);
                ctx.beginPath();
                ctx.moveTo(0, Math.round(y(chart.limits[l].value)) + 0.5);
                ctx.lineTo(w, Math.round(y(chart.limits[l].value)) + 0.5);
                ctx.stroke();
            }
            ctx.setLineDash([]);
            ctx.strokeStyle = chart.color;
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            var prev = null;
            for (var i = 0; i < chart.points.length; i++) {
                var p = chart.points[i];
                if (typeof p[1] !== "number") { prev = null; continue; }
                if (prev === null || p[0] - prev > 3 * chart.step) ctx.moveTo(x(p[0]), y(p[1]));
                else ctx.lineTo(x(p[0]), y(p[1]));
                prev = p[0];
            }
            ctx.stroke();
        }
    }
}
