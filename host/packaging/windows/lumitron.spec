# PyInstaller spec for the Windows app (onedir, windowed): dist/Lumitron/Lumitron.exe.
# Built by .github/workflows/release.yml:  uv run --locked --extra ui --group packaging pyinstaller --noconfirm
#   --distpath dist --workpath build packaging/windows/lumitron.spec   (cwd: host/)
# -*- mode: python -*-

import os

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

datas = collect_data_files("lumitron_host")      # QML, assets
datas += copy_metadata("lumitron")               # importlib.metadata.version("lumitron") -> update checks

a = Analysis(
    [os.path.join(SPECPATH, "lumitron_app.py")],
    pathex=[os.path.join(SPECPATH, "..", "..", "src")],
    datas=datas,
    hiddenimports=["lumitron_host.cli", "lumitron_host.ui.pyside_host", "lumitron_host.host_update"],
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
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Lumitron", upx=False)
