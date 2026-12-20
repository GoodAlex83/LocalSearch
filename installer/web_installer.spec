# -*- mode: python ; coding: utf-8 -*-
"""Onefile LocalSearch_Installer.exe

  pyinstaller --clean --noconfirm installer/web_installer.spec
"""
from PyInstaller.utils.hooks import collect_submodules

tk_hidden = collect_submodules("tkinter")

a = Analysis(
    ["web_installer.py"],
    pathex=[".."],
    binaries=[],
    datas=[],
    hiddenimports=tk_hidden
    + [
        "app",
        "app.update",
        "app.update.ipc",
        "app.update.update_channel",
        "app.utils.windows_utils",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["PySide6", "pypdf"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="LocalSearch_Installer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="../assets/app.ico",
)
