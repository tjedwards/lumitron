import QtQuick

// A 21x31 panel picture: the nearest-neighbour PNG behind an LED-dot grid, or, for a scene
// without a thumbnail, its initials on its color (or one hashed from the name).
Rectangle {
    id: thumb
    property string name: ""
    property string title: ""
    property string source: ""            // "lumitron_assets/<name>.png", relative to lumitron_host/
    property string tint: ""
    property bool landscapeOnly: false
    readonly property int gridCols: landscapeOnly ? 31 : 21
    readonly property int gridRows: landscapeOnly ? 21 : 31
    implicitWidth: landscapeOnly ? 93 : 63
    implicitHeight: landscapeOnly ? 63 : 93
    color: img.visible ? "#000000" : tint !== "" ? tint : hashColor(name)

    function hashColor(s) {
        var h = 0;
        for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 360;
        return Qt.hsla(h / 360, 0.45, 0.42, 1);
    }
    function initials(s) {
        var w = String(s || "?").split(/[\s_\-]+/).filter((x) => x.length > 0);
        return (w.length >= 2 ? w[0][0] + w[1][0] : String(s || "?").substring(0, 2)).toUpperCase();
    }

    Image {          // thumbnails live two levels up from this file
        id: img
        anchors.fill: parent
        source: thumb.source ? Qt.resolvedUrl("../../" + thumb.source) : ""
        smooth: false; visible: status === Image.Ready
    }
    Text {
        anchors.centerIn: parent
        visible: !img.visible && thumb.width >= 18
        text: thumb.initials(thumb.title || thumb.name)
        color: "white"; style: Text.Raised; styleColor: "#60000000"
        font { bold: true; pixelSize: Math.max(8, thumb.width * 0.32) }
    }
    Canvas {         // LED-dot look: dark gaps between the panel cells, when cells are big enough
        anchors.fill: parent
        visible: img.visible && thumb.width / thumb.gridCols >= 3
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        onVisibleChanged: requestPaint()
        onPaint: {
            var ctx = getContext("2d");
            ctx.reset();
            var cols = thumb.gridCols, rows = thumb.gridRows;
            var cw = width / cols, ch = height / rows, gap = Math.max(1, Math.round(cw * 0.2));
            ctx.fillStyle = "rgba(0,0,0,0.55)";
            for (var x = 0; x <= cols; x++) ctx.fillRect(Math.round(x * cw) - gap / 2, 0, gap, height);
            for (var y = 0; y <= rows; y++) ctx.fillRect(0, Math.round(y * ch) - gap / 2, width, gap);
        }
    }
    Rectangle { anchors.fill: parent; color: "transparent"; border.color: "#26FFFFFF" }
}
