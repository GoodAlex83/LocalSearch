"""Root agent stays the autostart target. The updater does not replace itself."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app.agent import autostart


class _Key:
    def __init__(self, store: dict, writable: bool):
        self.store = store
        self.writable = writable

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _Reg:
    HKEY_CURRENT_USER = object()
    KEY_SET_VALUE = 1
    REG_SZ = 1

    def __init__(self, store: dict):
        self.store = store

    def OpenKey(self, hive, path, reserved=0, access=0):
        return _Key(self.store, writable=bool(access))

    def QueryValueEx(self, key, name):
        if name not in self.store:
            raise FileNotFoundError(name)
        return self.store[name], 1

    def SetValueEx(self, key, name, reserved, typ, value):
        assert key.writable
        self.store[name] = value


def _layout(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "LocalSearch"
    slot = root / ".updates" / "slots" / "1.2.3-abc"
    slot.mkdir(parents=True)
    (root / ".updates" / "active.json").write_text("{}", encoding="utf-8")
    (root / "LocalSearchAgent.exe").write_bytes(b"MZ")
    (slot / "LocalSearch.exe").write_bytes(b"MZ")
    (slot / "LocalSearchAgent.exe").write_bytes(b"MZ")
    return root, slot


def test_frozen_command_uses_root_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root, slot = _layout(tmp_path)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(slot / "LocalSearch.exe"))
    monkeypatch.delenv("LOCALSEARCH_INSTALL_ROOT", raising=False)
    assert autostart._agent_command() == f'"{root / "LocalSearchAgent.exe"}"'


def test_missing_run_value_is_not_created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root, slot = _layout(tmp_path)
    store: dict = {}
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(slot / "LocalSearch.exe"))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("LOCALSEARCH_INSTALL_ROOT", raising=False)
    monkeypatch.setitem(sys.modules, "winreg", _Reg(store))
    assert autostart.retarget_autostart_if_ours(root) is False
    assert store == {}


def test_slot_run_value_is_rewritten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root, slot = _layout(tmp_path)
    store = {autostart.VALUE_NAME: f'"{slot / "LocalSearchAgent.exe"}"'}
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(slot / "LocalSearch.exe"))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("LOCALSEARCH_INSTALL_ROOT", raising=False)
    monkeypatch.setitem(sys.modules, "winreg", _Reg(store))
    assert autostart.retarget_autostart_if_ours(root) is True
    assert store[autostart.VALUE_NAME] == f'"{root / "LocalSearchAgent.exe"}"'


def test_updater_does_not_replace_its_own_exe(tmp_path: Path):
    from app.update.updater_main import root_components_to_refresh

    root = tmp_path / "LocalSearch"
    root.mkdir()
    updater = root / "Updater.exe"
    updater.write_bytes(b"running-updater")
    (root / "_internal").mkdir()
    dll = root / "_internal" / "base_library.zip"
    dll.write_bytes(b"old-dll")
    changed = root_components_to_refresh(
        root,
        [
            {"path": "Updater.exe", "sha256": "ab" * 32, "size": 1},
            {"path": "_internal/base_library.zip", "sha256": "cd" * 32, "size": 1},
            {"path": "LocalSearch.exe", "sha256": "ef" * 32, "size": 1},
        ],
    )
    assert updater.read_bytes() == b"running-updater"
    assert dll.read_bytes() == b"old-dll"
    assert changed == ["Updater.exe", "_internal/base_library.zip", "LocalSearch.exe"]


def test_matching_root_exe_needs_no_installer(tmp_path: Path):
    import hashlib

    from app.update.updater_main import root_components_to_refresh

    root = tmp_path / "LocalSearch"
    root.mkdir()
    payload = b"same"
    (root / "Updater.exe").write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    assert (
        root_components_to_refresh(
            root, [{"path": "Updater.exe", "sha256": digest, "size": len(payload)}]
        )
        == []
    )


def test_missing_updater_asks_for_the_github_installer(tmp_path: Path):
    from app.update.root_restore import restore_message, root_restore_reason

    root = tmp_path / "LocalSearch"
    (root / ".updates").mkdir(parents=True)
    (root / ".updates" / "active.json").write_text("{}", encoding="utf-8")
    info = root_restore_reason(root)
    assert info is not None
    assert info["missing"] == ["Updater.exe"]
    text = restore_message(info)
    assert "Updater.exe" in text
    assert "github.com/GoodAlex83/LocalSearch" in text
    assert not (root / "Updater.exe").exists()


def test_stale_root_journal_is_reported_and_files_stay(tmp_path: Path):
    from app.update.root_restore import root_restore_reason

    root = tmp_path / "LocalSearch"
    work = root / ".updates" / "work_abc"
    work.mkdir(parents=True)
    (root / "Updater.exe").write_bytes(b"old")
    (work / "journal.json").write_text(
        json.dumps(
            {
                "root_refresh_required": ["Updater.exe", "_internal/python311.dll"],
                "root_refresh_installer": "https://github.com/GoodAlex83/LocalSearch/releases/latest/download/LocalSearch_Installer.exe",
            }
        ),
        encoding="utf-8",
    )
    info = root_restore_reason(root)
    assert info is not None
    assert info["files"] == ["Updater.exe", "_internal/python311.dll"]
    assert (root / "Updater.exe").read_bytes() == b"old"


def test_root_update_dir_journal_is_detected(tmp_path: Path):
    from app.update.root_restore import root_restore_reason

    root = tmp_path / "LocalSearch"
    (root / ".updates").mkdir(parents=True)
    (root / "Updater.exe").write_bytes(b"old")
    work = root / "update_deadbeef"
    work.mkdir(parents=True)
    (work / "journal.json").write_text(
        json.dumps({"root_refresh_required": ["Updater.exe"]}),
        encoding="utf-8",
    )
    info = root_restore_reason(root)
    assert info is not None
    assert info["files"] == ["Updater.exe"]


def test_refreshed_root_files_clear_stale_restore_notice(tmp_path: Path):
    import os

    from app.update.root_restore import root_restore_reason

    root = tmp_path / "LocalSearch"
    (root / ".updates").mkdir(parents=True)
    updater = root / "Updater.exe"
    updater.write_bytes(b"new")
    work = root / "update_deadbeef"
    work.mkdir(parents=True)
    journal = work / "journal.json"
    journal.write_text(
        json.dumps({"root_refresh_required": ["Updater.exe"]}),
        encoding="utf-8",
    )
    j_mtime = journal.stat().st_mtime
    os.utime(updater, (j_mtime + 10, j_mtime + 10))
    assert root_restore_reason(root) is None


def test_source_tree_does_not_ask_for_reinstall(tmp_path: Path):
    from app.update.root_restore import root_restore_reason

    assert root_restore_reason(tmp_path) is None


def test_slot_task_moves_to_root_and_keeps_spaces(tmp_path: Path, monkeypatch):
    from app.indexer import mft_service as mft

    root = tmp_path / "Program Files" / "LocalSearch"
    slot = root / ".updates" / "slots" / "1.2.3-abc"
    slot.mkdir(parents=True)
    (root / ".updates" / "active.json").write_text("{}", encoding="utf-8")
    (root / "LocalSearch.exe").write_bytes(b"MZ")
    (slot / "LocalSearch.exe").write_bytes(b"MZ")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(slot / "LocalSearch.exe"))
    monkeypatch.delenv("LOCALSEARCH_INSTALL_ROOT", raising=False)
    query = (
        "Task To Run: "
        + str(slot / "LocalSearch.exe")
        + " --mft-daemon\n"
        "Scheduled Task State: Enabled\n"
    )
    plan = mft.helper_migration_commands(
        new_exe=mft.stable_helper_executable(),
        query_text=query,
    )
    assert plan["action"] == "migrate"
    command = plan["commands"][0]
    assert "Program Files" in command
    assert ".updates\\slots" not in command.replace("/", "\\")
    assert "/Run" not in command
    assert len(plan["commands"]) == 1


def test_disabled_task_is_not_enabled():
    from app.indexer import mft_service as mft

    query = (
        r"Task To Run: D:\Old\LocalSearch\.updates\slots\1\LocalSearch.exe --mft-daemon" "\n"
        "Scheduled Task State: Disabled\n"
    )
    plan = mft.helper_migration_commands(
        new_exe=Path(r"C:\Program Files\LocalSearch\LocalSearch.exe"),
        query_text=query,
    )
    assert plan["action"] == "unchanged"
    assert plan["commands"] == []
    assert plan["indexing"] == "normal"


def test_uac_refusal_keeps_normal_indexing(tmp_path: Path, monkeypatch):
    from app.indexer import mft_service as mft

    root = tmp_path / "LocalSearch"
    slot = root / ".updates" / "slots" / "1.2.3-abc"
    slot.mkdir(parents=True)
    (root / ".updates" / "active.json").write_text("{}", encoding="utf-8")
    (root / "LocalSearch.exe").write_bytes(b"MZ")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(slot / "LocalSearch.exe"))
    monkeypatch.delenv("LOCALSEARCH_INSTALL_ROOT", raising=False)

    class Cfg:
        ntfs_fast_index = True
        ntfs_usn_live = True
        metadata_backend = "mft"

    cfg = Cfg()
    saved: list = []
    monkeypatch.setattr(mft, "load_config", lambda: cfg)
    monkeypatch.setattr(mft, "save_config", lambda item: saved.append(item))
    monkeypatch.setattr(mft, "query_helper_task", lambda: None)

    def elevate(commands):
        assert commands
        assert ".updates" not in commands[0]
        raise PermissionError("UAC cancelled")

    monkeypatch.setattr(mft, "_run_elevated_schtasks", elevate)
    result = mft.install_helper()
    assert result["indexing"] == "normal"
    assert cfg.ntfs_usn_live is False
    assert cfg.metadata_backend == "scandir"
    assert saved


def test_other_install_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root, slot = _layout(tmp_path)
    other = r'"D:\Other\LocalSearch\LocalSearchAgent.exe"'
    store = {autostart.VALUE_NAME: other}
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(slot / "LocalSearch.exe"))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("LOCALSEARCH_INSTALL_ROOT", raising=False)
    monkeypatch.setitem(sys.modules, "winreg", _Reg(store))
    assert autostart.retarget_autostart_if_ours(root) is False
    assert store[autostart.VALUE_NAME] == other
