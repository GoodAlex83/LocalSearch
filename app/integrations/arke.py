"""Talk to Arke 0.14 through ``arke.exe --api -``."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

_COMMANDS: dict[str, tuple[float, bool]] = {}


def find_arke_exe(explicit: str | None = None, *, localappdata: Path | None = None) -> Path | None:
    """Use an absolute chosen path, otherwise the standard install. Never a document folder."""
    if explicit:
        chosen = Path(explicit)
        if chosen.is_absolute() and chosen.is_file():
            return chosen
        return None
    root = localappdata if localappdata is not None else Path(os.environ.get("LOCALAPPDATA", ""))
    candidate = root / "Programs" / "Arke" / "arke.exe"
    if candidate.is_file():
        return candidate
    return None


def open_request(target: str, *, new_tab: bool = False) -> dict:
    """A file is its parent folder plus the file name. A folder is the folder itself."""
    path = Path(target)
    try:
        is_dir = path.is_dir()
    except OSError:
        is_dir = False
    try:
        is_file = path.is_file()
    except OSError:
        is_file = False
    if is_dir:
        body: dict = {"v": 1, "cmd": "open", "path": str(path)}
    elif is_file or path.suffix:
        body = {"v": 1, "cmd": "open", "path": str(path.parent), "select": [path.name]}
    else:
        body = {"v": 1, "cmd": "open", "path": str(path)}
    if new_tab:
        body["new_tab"] = True
    return body


def call_arke(exe: Path, request: dict, *, timeout: float = 5.0, run=None) -> dict:
    """Send one JSON object on stdin and read one JSON reply."""
    payload = json.dumps(request, ensure_ascii=False).encode("utf-8")
    runner = run or subprocess.run
    kwargs = {
        "args": [str(exe), "--api", "-"],
        "input": payload,
        "capture_output": True,
        "timeout": timeout,
        "shell": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = runner(**kwargs)
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": "timeout", "message": "Arke не відповів", "raw": {}}
    text = ""
    stdout = getattr(completed, "stdout", b"") or b""
    if isinstance(stdout, bytes):
        text = stdout.decode("utf-8", errors="replace").strip()
    else:
        text = str(stdout).strip()
    try:
        data = json.loads(text) if text else {}
    except json.JSONDecodeError:
        return {"ok": False, "code": "bad_json", "message": text[:200], "raw": {}}
    if not isinstance(data, dict):
        return {"ok": False, "code": "bad_json", "message": "відповідь не об'єкт", "raw": {}}
    error = data.get("error")
    if getattr(completed, "returncode", 0) not in (0, None) or isinstance(error, dict):
        code = str((error or {}).get("code") or "error")
        message = str((error or {}).get("message") or "")
        return {"ok": False, "code": code, "message": message, "raw": data}
    return {"ok": True, "code": "", "message": "", "raw": data}


def commands_supported(exe: Path, *, run=None) -> bool:
    """Remember the commands probe until the executable changes."""
    try:
        stamp = exe.stat().st_mtime
    except OSError:
        return False
    cached = _COMMANDS.get(str(exe))
    if cached is not None and cached[0] == stamp:
        return cached[1]
    reply = call_arke(exe, {"v": 1, "cmd": "commands"}, run=run)
    raw = reply.get("raw") or {}
    ok = bool(reply.get("ok") and raw.get("v") == 1 and isinstance(raw.get("commands"), list))
    _COMMANDS[str(exe)] = (stamp, ok)
    return ok


def clear_commands_cache() -> None:
    _COMMANDS.clear()


def active_folder_from_state(state: dict) -> str | None:
    """Active pane folder from a state reply with selection=false. Other kinds are ignored."""
    windows = state.get("windows") if isinstance(state, dict) else None
    if not isinstance(windows, list):
        return None
    for window in windows:
        if not isinstance(window, dict) or not window.get("active"):
            continue
        for tab in window.get("tabs") or []:
            if not isinstance(tab, dict) or not tab.get("active"):
                continue
            for pane in tab.get("panes") or []:
                if not isinstance(pane, dict) or not pane.get("active"):
                    continue
                location = pane.get("location") or {}
                if isinstance(location, dict) and location.get("kind") == "folder":
                    path = location.get("path")
                    if isinstance(path, str) and path.strip():
                        return path
    return None


def query_active_folder(exe: Path, *, run=None, timeout: float = 5.0) -> str | None:
    reply = call_arke(exe, {"v": 1, "cmd": "state", "selection": False}, run=run, timeout=timeout)
    if not reply.get("ok"):
        return None
    return active_folder_from_state(reply.get("raw") or {})
