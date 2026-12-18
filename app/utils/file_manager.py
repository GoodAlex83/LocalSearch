"""Show a file in Windows or in Arke. The default stays Windows."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.integrations.arke import (
    call_arke,
    commands_supported,
    find_arke_exe,
    open_request,
    query_active_folder,
)
from app.utils.windows_utils import reveal_in_explorer


@dataclass
class RevealOutcome:
    opened: str
    offer_windows: bool = False
    message: str = ""
    parent: str = ""


def reveal_location(
    path: str,
    *,
    mode: str = "windows",
    arke_exe: str = "",
    new_tab: bool = False,
    windows=None,
    run=None,
    finder=find_arke_exe,
) -> RevealOutcome:
    if windows is None:
        windows = reveal_in_explorer
    choice = (mode or "windows").strip().lower()
    if choice not in {"windows", "arke", "auto"}:
        choice = "windows"
    if choice == "windows":
        windows(path)
        return RevealOutcome(opened="windows")

    exe = finder(arke_exe or None)
    if exe is None or not commands_supported(exe, run=run):
        if choice == "auto":
            windows(path)
            return RevealOutcome(opened="windows")
        return RevealOutcome(opened="none", offer_windows=True, message="Arke не знайдено")

    reply = call_arke(exe, open_request(path, new_tab=new_tab), run=run)
    if reply["code"] in {"timeout", "bad_json"}:
        return RevealOutcome(
            opened="none",
            offer_windows=True,
            message="Arke не підтвердив відкриття. Можна відкрити через Windows.",
        )
    if reply["code"] == "not_found":
        parent = str(Path(path).parent)
        parent_reply = call_arke(exe, {"v": 1, "cmd": "open", "path": parent}, run=run)
        if parent_reply.get("ok"):
            return RevealOutcome(
                opened="arke",
                message="Файл не знайдено. Відкрито батьківську папку.",
                parent=parent,
            )
        return RevealOutcome(
            opened="none",
            offer_windows=True,
            message="Файл і батьківська папка недоступні.",
            parent=parent,
        )
    if not reply.get("ok"):
        return RevealOutcome(
            opened="none",
            offer_windows=True,
            message=reply.get("message") or "Arke відхилив команду",
        )
    return RevealOutcome(opened="arke")


def arke_search_folder(
    *,
    enabled: bool,
    arke_exe: str = "",
    run=None,
    finder=find_arke_exe,
) -> str | None:
    """Return the active Arke folder when the optional folder-search flag is on."""
    if not enabled:
        return None
    exe = finder(arke_exe or None)
    if exe is None:
        return None
    return query_active_folder(exe, run=run)
