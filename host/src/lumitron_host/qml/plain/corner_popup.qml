import QtQuick
import QtQuick.Window
import "../lumitron"

// Plain-window Corner Park HUD (no layer-shell): a frameless, always-on-top tool window kept in
// the bottom-left corner of its screen. Used by the PySide6 host (Windows; Linux opt-in).
CornerHud {
    flags: Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint
    // Bindings, not one-shot: the card grows and shrinks (expand, audio pills).
    x: Screen.virtualX
    y: Screen.virtualY + Screen.desktopAvailableHeight - height
}
