# -*- mode: python ; coding: utf-8 -*-
"""Standalone Updater.exe (onefile, no PySide6).

  pyinstaller --noconfirm --clean Updater.spec
"""
a = Analysis(
    ["app/update/updater_main.py"],
    pathex=[],
    binaries=[],
    datas=[
        ("app/update/public_key.pem", "app/update"),
    ],
    hiddenimports=[
        "app.update.ipc",
        "app.utils.windows_utils",
        "cryptography",
        "cryptography.hazmat",
        "cryptography.hazmat.primitives",
        "cryptography.hazmat.primitives.asymmetric",
        "cryptography.hazmat.primitives.asymmetric.ed25519",
        "cryptography.hazmat.primitives.serialization",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["PySide6", "shiboken6", "pypdf", "watchdog"],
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
    name="Updater",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=["assets/app.ico"],
)
