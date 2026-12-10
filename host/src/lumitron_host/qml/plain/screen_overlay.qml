import QtQuick
import QtQuick.Window
import "../lumitron"

// Plain-window screen selector (no layer-shell): a frameless, always-on-top, screen-sized tool
// window. Deliberately not Window.FullScreen: a transparent exclusive-fullscreen window can be
// promoted to an opaque flip-model surface on Windows. Capture exclusion is applied in-process by
// the PySide6 host (ui/pyside_host.py). Used by the PySide6 host (Windows; Linux opt-in).
ScreenSelector {
    flags: Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint
    x: Screen.virtualX
    y: Screen.virtualY
    Component.onCompleted: requestActivate()
}
