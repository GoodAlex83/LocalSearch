"""Build three onedir bootstrap wrappers (not onefile).

Onefile root wrappers crash after in-place update when the previous process
left ``_PYI_ARCHIVE_FILE`` pointing at the same LocalSearch.exe path without
``_PYI_APPLICATION_HOME_DIR``. Onedir bootloaders do not require that variable.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC_DIR = ROOT / "build" / "bootstrap_specs"
DIST = ROOT / "dist" / "bootstrap_wrappers"

SPECS = [
    ("app/bootstrap/gui.py", "LocalSearch", False),
    ("app/bootstrap/agent.py", "LocalSearchAgent", False),
    ("app/bootstrap/indexer.py", "LocalSearchIndexer", True),
]


def main() -> int:
    SPEC_DIR.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)
    for script, name, console in SPECS:
        cmd = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onedir",
            f"--name={name}",
            f"--specpath={SPEC_DIR}",
            f"--distpath={DIST}",
            f"--workpath={ROOT / 'build' / 'bootstrap' / name}",
            f"--icon={ROOT / 'assets' / 'app.ico'}",
            "--exclude-module=PySide6",
            "--exclude-module=shiboken6",
            "--exclude-module=pypdf",
            "--exclude-module=watchdog",
            "--exclude-module=numpy",
            "--exclude-module=cryptography",
            "--exclude-module=bcrypt",
            "--exclude-module=PIL",
            "--exclude-module=sqlite3",
            "--hidden-import=app.bootstrap.launcher",
            "--hidden-import=app.update.slots",
            "--hidden-import=app.update.pyi_env",
        ]
        if not console:
            cmd.append("--windowed")
        else:
            cmd.append("--console")
        cmd.append(str(ROOT / script))
        print("[*]", " ".join(cmd))
        proc = subprocess.run(cmd, cwd=str(ROOT))
        if proc.returncode != 0:
            return proc.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
