"""P0.1: uninstall must not delete foreign files; unknown folders are rejected first."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.update.slots import is_user_path, slot_path


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    local = tmp_path / "LocalAppData"
    roaming = tmp_path / "Roaming"
    local.mkdir()
    roaming.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(roaming))
    killed: list[str] = []

    import installer.web_installer as inst

    monkeypatch.setattr(inst, "_kill_app_processes", lambda target=None: killed.append(str(target or "")))
    monkeypatch.setattr(inst, "_run_hidden", lambda *a, **k: None)

    class _Key:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(
        "winreg.OpenKey",
        lambda *a, **k: _Key(),
        raising=False,
    )
    return {"killed": killed, "local": local, "roaming": roaming}


def _product_dir(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "LocalSearch.exe").write_bytes(b"MZ")
    (root / "_internal").mkdir()
    (root / "_internal" / "python312.dll").write_bytes(b"dll")
    (root / "sentinel.txt").write_text("foreign", encoding="utf-8")
    (root / "report.docx").write_bytes(b"doc")
    return root


def test_is_user_path_keeps_env_and_updates(tmp_path: Path):
    assert is_user_path(".env") is True
    assert is_user_path(".env.local") is True
    assert is_user_path("./config.json") is True
    assert is_user_path(".updates/active.json") is True
    assert is_user_path("LocalSearch.exe") is False
    with pytest.raises(ValueError):
        slot_path(tmp_path, ".")
    with pytest.raises(ValueError):
        slot_path(tmp_path, "..")
    with pytest.raises(ValueError):
        slot_path(tmp_path, "../escape")


def test_unknown_folder_rejected_before_kill(isolated_env, tmp_path: Path):
    from installer.web_installer import uninstall

    foreign = tmp_path / "Downloads"
    foreign.mkdir()
    (foreign / "sentinel.txt").write_text("keep", encoding="utf-8")
    (foreign / "photo.jpg").write_bytes(b"img")
    ok, msg = uninstall(install_dir=str(foreign), confirm=False, wipe_data=False)
    assert ok is False
    assert (foreign / "sentinel.txt").read_text(encoding="utf-8") == "keep"
    assert (foreign / "photo.jpg").is_file()
    assert isolated_env["killed"] == []
    assert "LocalSearch" in msg or "не" in msg.lower() or "окрем" in msg.lower()


def test_both_uninstall_modes_keep_sentinel(isolated_env, tmp_path: Path):
    from installer.web_installer import uninstall

    for wipe in (False, True):
        folder = _product_dir(tmp_path / ("keep" if not wipe else "wipe"))
        ok, msg = uninstall(install_dir=str(folder), confirm=False, wipe_data=wipe)
        assert (folder / "sentinel.txt").is_file(), msg
        assert (folder / "report.docx").is_file(), msg
        assert ok is True, msg


def test_other_drive_keeps_existing_database_path(isolated_env, tmp_path: Path, monkeypatch):
    from installer import web_installer as inst

    profile = isolated_env["local"] / "LocalSearch"
    profile.mkdir()
    db = tmp_path / "IndexDrive" / "file_cache.db"
    db.parent.mkdir()
    db.write_bytes(b"sqlite-existing")
    (profile / "config.json").write_text(
        json.dumps({"database_path": str(db), "version": "1.2.3", "update_source": "github"}),
        encoding="utf-8",
    )
    new_root = tmp_path / "OtherDrive" / "LocalSearch"
    new_root.mkdir(parents=True)
    monkeypatch.setattr(inst, "default_install_dir", lambda: str(new_root))
    from app.install.layout import prepare_client_config

    cfg = prepare_client_config("1.2.4", str(new_root), profile_dir=profile)
    assert Path(cfg["database_path"]) == db
    assert db.read_bytes() == b"sqlite-existing"
    assert not (new_root / "data" / "file_cache.db").exists()


def test_zip_in_cwd_is_not_an_install_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "update.zip").write_bytes(b"PK")
    (tmp_path / "version.json").write_text('{"version":"9.9.9"}', encoding="utf-8")
    monkeypatch.delenv("LOCALSEARCH_PAYLOAD_DIR", raising=False)
    from installer.web_installer import find_local_payload

    assert find_local_payload() is None


def test_repeat_uninstall_is_safe(isolated_env, tmp_path: Path):
    from installer.web_installer import uninstall

    folder = _product_dir(tmp_path / "again")
    ok1, _ = uninstall(install_dir=str(folder), confirm=False, wipe_data=False)
    before = len(isolated_env["killed"])
    ok2, msg2 = uninstall(install_dir=str(folder), confirm=False, wipe_data=False)
    assert ok1 is True
    assert ok2 is False
    assert len(isolated_env["killed"]) == before
    assert (folder / "sentinel.txt").is_file()
    assert (folder / "report.docx").is_file()
    assert "LocalSearch" in msg2
