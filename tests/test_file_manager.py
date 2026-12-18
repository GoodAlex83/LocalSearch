"""Reveal follows the chosen program and does not open both at once."""

from __future__ import annotations

import json

from app.integrations.arke import clear_commands_cache
from app.utils.file_manager import reveal_location


class _Done:
    def __init__(self, stdout: bytes, returncode: int = 0) -> None:
        self.stdout = stdout
        self.returncode = returncode


def test_windows_mode_does_not_start_arke(tmp_path):
    calls = {"windows": 0, "arke": 0}

    def windows(_path: str) -> None:
        calls["windows"] += 1

    def run(**_kwargs):
        calls["arke"] += 1
        return _Done(b'{"v":1,"ok":true}')

    outcome = reveal_location(
        str(tmp_path / "a.txt"),
        mode="windows",
        arke_exe=str(tmp_path / "arke.exe"),
        windows=windows,
        run=run,
    )
    assert outcome.opened == "windows"
    assert calls == {"windows": 1, "arke": 0}


def test_auto_without_exe_uses_windows_once(tmp_path):
    calls = {"windows": 0}
    outcome = reveal_location(
        str(tmp_path / "a.txt"),
        mode="auto",
        finder=lambda _explicit=None: None,
        windows=lambda _path: calls.__setitem__("windows", calls["windows"] + 1),
        run=lambda **_k: (_ for _ in ()).throw(AssertionError("arke")),
    )
    assert outcome.opened == "windows"
    assert calls["windows"] == 1
    assert outcome.offer_windows is False


def test_timeout_offers_windows_without_opening(tmp_path):
    import subprocess

    exe = tmp_path / "arke.exe"
    exe.write_bytes(b"arke")
    clear_commands_cache()
    state = {"n": 0}

    sent: list[dict] = []

    def run(**kwargs):
        state["n"] += 1
        sent.append(json.loads(kwargs["input"].decode("utf-8")))
        if state["n"] == 1:
            return _Done(b'{"v":1,"commands":[{"id":"refresh","name":"Refresh"}]}')
        raise subprocess.TimeoutExpired(cmd="arke", timeout=5)

    windows = {"n": 0}
    outcome = reveal_location(
        r"D:\Річні звіти\2026\Звіт № 7.xlsx",
        mode="arke",
        arke_exe=str(exe),
        new_tab=True,
        windows=lambda _path: windows.__setitem__("n", windows["n"] + 1),
        run=run,
    )
    assert outcome.opened == "none"
    assert outcome.offer_windows is True
    assert windows["n"] == 0
    assert sent[1]["select"] == ["Звіт № 7.xlsx"]
    assert sent[1]["new_tab"] is True


def test_arke_folder_search_stays_off_by_default(tmp_path):
    from app.utils.file_manager import arke_search_folder

    assert (
        arke_search_folder(
            enabled=False,
            finder=lambda _e=None: tmp_path / "arke.exe",
            run=lambda **_k: (_ for _ in ()).throw(AssertionError("arke")),
        )
        is None
    )


def test_arke_folder_search_reads_active_folder(tmp_path):
    from app.utils.file_manager import arke_search_folder

    exe = tmp_path / "arke.exe"
    exe.write_bytes(b"arke")
    clear_commands_cache()

    def run(**kwargs):
        body = json.loads(kwargs["input"].decode("utf-8"))
        assert body == {"v": 1, "cmd": "state", "selection": False}
        payload = {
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
                                    "location": {"kind": "folder", "path": r"D:\Work"},
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        return _Done(json.dumps(payload).encode("utf-8"))

    folder = arke_search_folder(enabled=True, arke_exe=str(exe), run=run)
    assert folder == r"D:\Work"


def test_not_found_opens_the_parent_once(tmp_path):
    exe = tmp_path / "arke.exe"
    exe.write_bytes(b"arke")
    clear_commands_cache()
    seen: list[dict] = []

    def run(**kwargs):
        body = json.loads(kwargs["input"].decode("utf-8"))
        seen.append(body)
        if body["cmd"] == "commands":
            return _Done(b'{"v":1,"commands":[{"id":"refresh","name":"Refresh"}]}')
        if body.get("select"):
            return _Done(b'{"v":1,"error":{"code":"not_found","message":"gone"}}', 1)
        return _Done(b'{"v":1,"ok":true}')

    outcome = reveal_location(
        r"D:\Docs\missing.txt",
        mode="arke",
        arke_exe=str(exe),
        windows=lambda _path: (_ for _ in ()).throw(AssertionError("windows")),
        run=run,
    )
    assert outcome.opened == "arke"
    assert outcome.parent == r"D:\Docs"
    assert seen[-1] == {"v": 1, "cmd": "open", "path": r"D:\Docs"}
