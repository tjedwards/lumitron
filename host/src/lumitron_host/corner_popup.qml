import QtQuick
import org.kde.layershell 1.0 as LayerShell
import "qml/lumitron"

// Linux-only (KDE layer-shell) wrapper for the Corner Park HUD; the body is qml/lumitron/CornerHud.qml.
// Other platforms and the PySide6 host load qml/plain/corner_popup.qml instead.
//   qml6 corner_popup.qml [-- --port 49152]
CornerHud {
    id: hud

    LayerShell.Window.anchors: (hud.cornerTop ? LayerShell.Window.AnchorTop : LayerShell.Window.AnchorBottom)
        | (hud.cornerRight ? LayerShell.Window.AnchorRight : LayerShell.Window.AnchorLeft)
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.exclusionZone: -1
    LayerShell.Window.margins.left: 0
    LayerShell.Window.margins.right: 0
    LayerShell.Window.margins.top: 0
    LayerShell.Window.margins.bottom: 0
    LayerShell.Window.keyboardInteractivity: hud.expanded
        ? LayerShell.Window.KeyboardInteractivityOnDemand
        : LayerShell.Window.KeyboardInteractivityNone
    LayerShell.Window.activateOnShow: false
    LayerShell.Window.scope: "lumitron-corner-hud"
}
