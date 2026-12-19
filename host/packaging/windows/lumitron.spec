# PyInstaller spec for the Windows app (onedir, windowed): dist/Lumitron/Lumitron.exe.
# Built by .github/workflows/release.yml:  uv run --locked --extra ui --group packaging pyinstaller --noconfirm
#   --distpath dist --workpath build packaging/windows/lumitron.spec   (cwd: host/)
# -*- mode: python -*-

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

datas = collect_data_files("lumitron_host")      # QML, assets
# The panel's frozen boot layer (panel_install.py writes it onto a blank board): .py files, which collect_data_files
# leaves out unless asked.
datas += collect_data_files("lumitron_host", subdir="lumitron_assets/panel_boot", include_py_files=True)
datas += copy_metadata("lumitron")               # importlib.metadata.version("lumitron") -> update checks
binaries = []
hiddenimports = ["lumitron_host.cli", "lumitron_host.ui.pyside_host", "lumitron_host.host_update",
                 "lumitron_host.desktop_app", "lumitron_host.image_cmd", "PySide6.QtWidgets"]
hiddenimports += collect_submodules("lumitron_host.oslayer.windows")
# Toasts: windows-toasts sits on pywinrt (PEP 420 `winrt` namespace, .pyd extensions + runtime DLLs), all imported
# lazily, so PyInstaller's analysis can't see them; mss is lazy too.
# pyserial picks its port enumerator (serial.tools.list_ports_windows) at import time and monitorcontrol its
# Dxva2 backend, both behind lazy imports ("Set up panel over USB", DDC/CI). `Lumitron.exe --selfcheck` in the
# release job imports them from the frozen app.
hiddenimports += ["lumitron_host.panel_usb", "lumitron_host.panel_install", "lumitron_host.displays.ddc_enum"]
# esptool flashes blank boards (imported lazily); its flasher stubs are JSON data files inside the package.
for pkg in ("windows_toasts", "winrt", "mss", "serial", "monitorcontrol", "esptool", "esp_pylib"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    [os.path.join(SPECPATH, "lumitron_app.py")],
    pathex=[os.path.join(SPECPATH, "..", "..", "src")],
    datas=datas,
    binaries=binaries,
    hiddenimports=hiddenimports,
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Lumitron",
    icon=str(Path(SPECPATH).parents[1] / "src" / "lumitron_host" / "lumitron_assets" / "brand" / "lumitron.ico"),
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Lumitron", upx=False)
