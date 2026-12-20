"""Arke requests stay on protocol v1 and do not invent a second open."""

from __future__ import annotations

import json
import os
from pathlib import Path

from app.integrations.arke import call_arke, clear_commands_cache, commands_supported, open_request


class _Done:
    def __init__(self, stdout: bytes, returncode: int = 0) -> None:
        self.stdout = stdout
        self.returncode = returncode


def test_open_request_splits_a_file_name():
    body = open_request(r"D:\Річні звіти\2026\Звіт № 7.xlsx", new_tab=True)
    assert body["v"] == 1
    assert body["cmd"] == "open"
    assert body["path"] == r"D:\Річні звіти\2026"
    assert body["select"] == ["Звіт № 7.xlsx"]
    assert body["new_tab"] is True
    encoded = json.dumps(body, ensure_ascii=False)
    assert "Звіт № 7.xlsx" in encoded


def test_commands_are_cached_until_the_exe_changes(tmp_path):
    exe = tmp_path / "arke.exe"
    exe.write_bytes(b"arke")
    clear_commands_cache()
    calls = {"n": 0}

    def run(**kwargs):
        calls["n"] += 1
        assert kwargs["args"] == [str(exe), "--api", "-"]
        assert kwargs["shell"] is False
        assert json.loads(kwargs["input"].decode("utf-8")) == {"v": 1, "cmd": "commands"}
        return _Done(b'{"v":1,"commands":[{"id":"open","name":"Open"}]}')

    assert commands_supported(exe, run=run) is True
    assert commands_supported(exe, run=run) is True
    assert calls["n"] == 1
    exe.write_bytes(b"arke2")
    os.utime(exe, (exe.stat().st_atime, exe.stat().st_mtime + 5))
    assert commands_supported(exe, run=run) is True
    assert calls["n"] == 2


def test_bad_json_and_not_found_are_codes(tmp_path):
    exe = tmp_path / "arke.exe"
    exe.write_bytes(b"arke")

    bad = call_arke(exe, {"v": 1, "cmd": "open"}, run=lambda **_k: _Done(b"not-json", 1))
    assert bad["code"] == "bad_json"
    missing = call_arke(
        exe,
        {"v": 1, "cmd": "open"},
        run=lambda **_k: _Done(b'{"v":1,"error":{"code":"not_found","message":"gone"}}', 1),
    )
    assert missing["code"] == "not_found"


def test_active_folder_from_state_ignores_non_folders():
    from app.integrations.arke import active_folder_from_state

    state = {
        "v": 1,
        "windows": [
            {
                "active": True,
                "tabs": [
                    {
                        "active": True,
                        "panes": [
                            {
                                "active": True,
                                "location": {"kind": "folder", "path": r"D:\Річні звіти\2026"},
                            }
                        ],
                    }
                ],
            }
        ],
    }
    assert active_folder_from_state(state) == r"D:\Річні звіти\2026"
    assert active_folder_from_state({"windows": [{"active": True, "tabs": []}]}) is None


def test_timeout_is_reported(tmp_path):
    import subprocess

    exe = Path(tmp_path / "arke.exe")
    exe.write_bytes(b"arke")

    def run(**_kwargs):
        raise subprocess.TimeoutExpired(cmd="arke", timeout=5)

    reply = call_arke(exe, {"v": 1, "cmd": "open"}, run=run)
    assert reply["code"] == "timeout"
    assert reply["ok"] is False


def test_open_request_treats_dotted_directory_as_folder(tmp_path: Path) -> None:
    d1 = tmp_path / "v1.2.3"
    d2 = tmp_path / ".config"
    d1.mkdir()
    d2.mkdir()
    for folder in (d1, d2):
        body = open_request(str(folder))
        assert body["path"] == str(folder)
        assert "select" not in body


def test_commands_supported_handles_missing_exe(tmp_path: Path) -> None:
    assert commands_supported(tmp_path / "missing.exe") is False
