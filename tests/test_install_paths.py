"""Install root must be the wrapper directory, not the active version slot."""

from __future__ import annotations

import json
from pathlib import Path

from app.update.slots import install_root_from_exe


def test_slot_exe_resolves_to_install_root(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("LOCALSEARCH_INSTALL_ROOT", raising=False)
    root = tmp_path / "LocalSearch"
    slot = root / ".updates" / "slots" / "1.2.3-abc"
    slot.mkdir(parents=True)
    (slot / "LocalSearch.exe").write_bytes(b"MZ")
    (slot / "_internal").mkdir()
    (slot / "_internal" / "python.dll").write_bytes(b"d")
    (root / ".updates" / "active.json").write_text(
        json.dumps({"slot": "1.2.3-abc", "version": "1.2.3", "confirmed": True}),
        encoding="utf-8",
    )
    assert install_root_from_exe(slot / "LocalSearch.exe") == root.resolve()


def test_flat_install_still_resolves(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("LOCALSEARCH_INSTALL_ROOT", raising=False)
    root = tmp_path / "Flat"
    root.mkdir()
    (root / "LocalSearch.exe").write_bytes(b"MZ")
    (root / "_internal").mkdir()
    assert install_root_from_exe(root / "LocalSearch.exe") == root.resolve()
