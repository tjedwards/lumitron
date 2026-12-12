import QtQuick
import QtQuick.Window
import "../lumitron"

// Plain-window Corner Park HUD (no layer-shell): a frameless, always-on-top tool window in the
// parking corner of its screen (hud.corner, default bottom-left), over any taskbar like the
// layer-shell surface. It takes no
// focus until expanded (the layer-shell wrapper: no keyboard while collapsed, never activated
// on show). Used by the PySide6 host (Windows; Linux opt-in).
CornerHud {
    id: hud
    flags: Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint
        | (hud.expanded ? 0 : Qt.WindowDoesNotAcceptFocus)
    // Bindings, not one-shot: the card grows and shrinks (expand, audio pills).
    x: hud.cornerRight ? Screen.virtualX + Screen.width - width : Screen.virtualX
    y: hud.cornerTop ? Screen.virtualY : Screen.virtualY + Screen.height - height
}
