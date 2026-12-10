import QtQuick
import org.kde.layershell 1.0 as LayerShell
import "qml/lumitron"

// Linux-only (KDE layer-shell) wrapper for the screen selector; the body is
// qml/lumitron/ScreenSelector.qml. Other platforms and the PySide6 host load
// qml/plain/screen_overlay.qml instead. screen.py's KWin capture-exclusion script matches this
// surface (class "qml", caption-less, covers the whole output).
ScreenSelector {
    LayerShell.Window.anchors: LayerShell.Window.AnchorTop | LayerShell.Window.AnchorBottom
        | LayerShell.Window.AnchorLeft | LayerShell.Window.AnchorRight
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.exclusionZone: -1
    LayerShell.Window.keyboardInteractivity: LayerShell.Window.KeyboardInteractivityExclusive
    LayerShell.Window.activateOnShow: true
    LayerShell.Window.scope: "lumitron-screen-selector"
}
