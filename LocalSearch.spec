# -*- mode: python ; coding: utf-8 -*-
"""Shared onedir bundle: LocalSearch + Agent + Indexer → dist/LocalSearch/

Build: pyinstaller --noconfirm --clean LocalSearch.spec
No --collect-all PySide6: stock hooks pull only imported Qt modules.
"""
from __future__ import annotations

QT_EXCLUDES = [
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtWebView",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DRender",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickControls2",
    "PySide6.QtQuickWidgets",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtDesigner",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
]

ASSET_DATAS = [
    ("assets/app.ico", "assets"),
    ("assets/app.png", "assets"),
    # Ed25519 public key for verifying signed update manifests (must ship with client).
    ("app/update/public_key.pem", "app/update"),
]

COMMON_HIDDEN = [
    "app.indexer.office_parser",
    "app.indexer.pdf_parser",
    "app.indexer.text_parser",
    "pypdf",
]

AGENT_HIDDEN = COMMON_HIDDEN + [
    "watchdog",
    "watchdog.observers",
    "watchdog.events",
]


def _merge_toc(*tocs):
    by_dest = {}
    conflicts = []
    for toc in tocs:
        for entry in toc or []:
            dest = entry[0]
            if dest in by_dest and by_dest[dest][1] != entry[1]:
                conflicts.append(f"{dest}: {by_dest[dest][1]} vs {entry[1]}")
                continue
            by_dest[dest] = entry
    if conflicts:
        preview = "\n  ".join(conflicts[:20])
        raise SystemExit(f"Shared COLLECT conflict ({len(conflicts)}):\n  {preview}")
    return list(by_dest.values())


gui_a = Analysis(
    ["app/main.py"],
    pathex=[],
    binaries=[],
    datas=list(ASSET_DATAS),
    hiddenimports=list(COMMON_HIDDEN),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=list(QT_EXCLUDES),
    noarchive=False,
    optimize=0,
)

agent_a = Analysis(
    ["app/agent/agent.py"],
    pathex=[],
    binaries=[],
    datas=list(ASSET_DATAS),
    hiddenimports=list(AGENT_HIDDEN),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=list(QT_EXCLUDES),
    noarchive=False,
    optimize=0,
)

indexer_a = Analysis(
    ["app/indexer/indexer.py"],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=list(COMMON_HIDDEN),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=list(QT_EXCLUDES) + ["PySide6", "shiboken6"],
    noarchive=False,
    optimize=0,
)

gui_pyz = PYZ(gui_a.pure)
agent_pyz = PYZ(agent_a.pure)
indexer_pyz = PYZ(indexer_a.pure)

gui_exe = EXE(
    gui_pyz, gui_a.scripts, [],
    exclude_binaries=True, name="LocalSearch", debug=False,
    bootloader_ignore_signals=False, strip=False, upx=False, console=False,
    disable_windowed_traceback=False, argv_emulation=False, target_arch=None,
    codesign_identity=None, entitlements_file=None, icon=["assets/app.ico"],
)
agent_exe = EXE(
    agent_pyz, agent_a.scripts, [],
    exclude_binaries=True, name="LocalSearchAgent", debug=False,
    bootloader_ignore_signals=False, strip=False, upx=False, console=False,
    disable_windowed_traceback=False, argv_emulation=False, target_arch=None,
    codesign_identity=None, entitlements_file=None, icon=["assets/app.ico"],
)
indexer_exe = EXE(
    indexer_pyz, indexer_a.scripts, [],
    exclude_binaries=True, name="LocalSearchIndexer", debug=False,
    bootloader_ignore_signals=False, strip=False, upx=False, console=True,
    disable_windowed_traceback=False, argv_emulation=False, target_arch=None,
    codesign_identity=None, entitlements_file=None, icon=["assets/app.ico"],
)

merged_binaries = _merge_toc(gui_a.binaries, agent_a.binaries, indexer_a.binaries)
merged_datas = _merge_toc(gui_a.datas, agent_a.datas, indexer_a.datas)

coll = COLLECT(
    gui_exe, agent_exe, indexer_exe, merged_binaries, merged_datas,
    strip=False, upx=False, upx_exclude=[], name="LocalSearch",
)
