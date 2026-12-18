"""Root EXE wrappers: recover incomplete updates, then launch active slot binary."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from app.update.slots import (
    UPDATES_DIR,
    install_root_from_exe,
    read_active,
    resolve_slot_dir,
    slot_path,
    write_active,
)


def _lock_owner_alive(root: Path) -> bool:
    from app.update.install_lock import lock_owner_alive

    return lock_owner_alive(root)


def recover_if_needed(root: Path) -> None:
    """Restore the previous slot only when nobody still holds the update lock."""
    active = read_active(root)
    if not active:
        return
    if active.get("confirmed", False):
        return
    if _lock_owner_alive(root):
        return
    previous = str(active.get("previous_slot") or "").strip()
    prev_ver = str(active.get("previous_version") or "").strip()
    if previous and slot_path(root, previous).is_dir():
        write_active(
            root,
            {
                "slot": previous,
                "version": prev_ver or active.get("version"),
                "confirmed": True,
                "previous_slot": previous,
                "previous_version": prev_ver,
                "recovered": True,
            },
        )


def find_target_exe(root: Path, exe_name: str) -> Path:
    """Prefer active slot; fall back to flat legacy layout next to wrapper."""
    recover_if_needed(root)
    slot = resolve_slot_dir(root)
    if slot is not None:
        candidate = slot / exe_name
        if candidate.is_file():
            return candidate
    # Legacy flat install: real binary + _internal beside wrapper (pre-slot layout)
    if (root / "_internal").is_dir():
        flat = root / exe_name
        if flat.is_file() and flat.resolve() != Path(sys.executable).resolve():
            return flat
    raise FileNotFoundError(
        f"Cannot find {exe_name} in active slot under {root / UPDATES_DIR}"
    )


def run(exe_name: str, argv: list[str] | None = None) -> int:
    """Launch slot executable and wait. Returns child exit code."""
    argv = list(sys.argv[1:] if argv is None else argv)
    self_path = Path(sys.executable).resolve()
    root = install_root_from_exe(self_path)

    # Dev mode (not frozen): dispatch into the real module without packaging it
    # into bootstrap onefile builds (avoid static imports of app.main / agent).
    if not getattr(sys, "frozen", False):
        return _run_dev(exe_name, argv)

    target = find_target_exe(root, exe_name)
    if target.resolve() == self_path:
        raise SystemExit(
            f"Bootstrap loop detected for {exe_name}. Reinstall LocalSearch."
        )

    from app.update.pyi_env import env_for_independent_frozen

    env = env_for_independent_frozen(
        extra={
            "LOCALSEARCH_INSTALL_ROOT": str(root),
            "LOCALSEARCH_SLOT_DIR": str(target.parent),
        },
    )
    creationflags = 0
    if os.name == "nt" and exe_name.lower() != "localsearchindexer.exe":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [str(target), *argv],
        cwd=str(target.parent),
        env=env,
        creationflags=creationflags,
    )
    return int(proc.wait())


def _run_dev(exe_name: str, argv: list[str]) -> int:
    """Only used when running from source; importlib keeps PyInstaller blind."""
    import importlib

    name = exe_name.lower()
    mapping = {
        "localsearch.exe": "app.main",
        "localsearchagent.exe": "app.agent.agent",
        "localsearchindexer.exe": "app.indexer.indexer",
    }
    mod_name = mapping.get(name)
    if not mod_name:
        raise SystemExit(f"Unknown bootstrap target: {exe_name}")
    mod = importlib.import_module(mod_name)
    return int(mod.main(argv))
