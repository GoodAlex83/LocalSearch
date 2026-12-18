# -*- mode: python ; coding: utf-8 -*-
"""Onefile root wrappers (no Qt). Built after LocalSearch.spec payload.

  pyinstaller --noconfirm --clean Bootstrap.spec
Outputs land in dist/ as LocalSearch.exe, LocalSearchAgent.exe, LocalSearchIndexer.exe
— then assemble_release_layout() moves the onedir payload into a version slot.
"""
from PyInstaller.building.api import COLLECT, EXE, PYZ
from PyInstaller.building.build_main import Analysis

COMMON_EXCLUDES = [
    "PySide6",
    "shiboken6",
    "pypdf",
    "watchdog",
    "numpy",
    "PIL",
]


def _onefile(script: str, name: str, console: bool) -> None:
    a = Analysis(
        [script],
        pathex=[],
        binaries=[],
        datas=[],
        hiddenimports=["app.bootstrap.launcher", "app.update.slots"],
        hookspath=[],
        hooksconfig={},
        runtime_hooks=[],
        excludes=list(COMMON_EXCLUDES),
        noarchive=False,
        optimize=0,
    )
    pyz = PYZ(a.pure)
    EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name=name,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        runtime_tmpdir=None,
        console=console,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=["assets/app.ico"],
    )


_onefile("app/bootstrap/gui.py", "LocalSearch", False)
_onefile("app/bootstrap/agent.py", "LocalSearchAgent", False)
_onefile("app/bootstrap/indexer.py", "LocalSearchIndexer", True)
