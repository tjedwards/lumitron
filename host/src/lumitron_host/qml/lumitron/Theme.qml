pragma Singleton
import QtQuick

// The manager's colors, in one place.
QtObject {
    readonly property color bg: "#0E1117"
    readonly property color bar: "#12161F"
    readonly property color card: "#151923"
    readonly property color line: "#18FFFFFF"       // card borders, dividers
    readonly property color fill: "#0EFFFFFF"       // idle control background
    readonly property color hover: "#1CFFFFFF"
    readonly property color text: "#E5E7EB"
    readonly property color strong: "#F8FAFC"
    readonly property color dim: "#9CA3AF"
    readonly property color faint: "#6B7280"
    readonly property color accent: "#38BDF8"
    readonly property color accentText: "#7DD3FC"
    readonly property color accentFill: "#2E38BDF8"
    readonly property color accentLine: "#8038BDF8"
    readonly property color ok: "#34D399"
    readonly property color warn: "#F59E0B"
    readonly property color err: "#F87171"
    readonly property color errText: "#FCA5A5"

    function rgb(c) { return Qt.rgba(c[0] / 255, c[1] / 255, c[2] / 255, 1); }
}
