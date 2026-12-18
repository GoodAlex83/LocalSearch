"""Version slot layout under {install}/.updates/."""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

UPDATES_DIR = ".updates"
SLOTS_DIR = "slots"
ACTIVE_NAME = "active.json"
STATE_NAME = "state.json"
LOCK_NAME = "update.lock"

USER_SKIP_NAMES = frozenset({"config.json", ".env"})
USER_SKIP_DIRS = frozenset({"data", "logs", "keys", UPDATES_DIR})


def install_root_from_exe(exe_path: Path | str | None = None) -> Path:
    """Resolve install root: env override, or directory containing .updates / wrappers."""
    env = os.environ.get("LOCALSEARCH_INSTALL_ROOT", "").strip()
    if env:
        return Path(env).resolve()
    start = Path(exe_path or os.environ.get("LOCALSEARCH_SLOT_DIR") or Path.cwd())
    if start.is_file():
        start = start.parent
    cur = start.resolve()
    for _ in range(8):
        # A version slot also contains LocalSearch.exe and _internal. Only the
        # directory that owns .updates/active.json is the install root.
        if (cur / UPDATES_DIR / ACTIVE_NAME).is_file():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    if ".updates" not in start.resolve().parts:
        flat = start if start.is_dir() else start.parent
        if (flat / "LocalSearch.exe").is_file() and (flat / "_internal").is_dir():
            return flat.resolve()
    return start.resolve()


def updates_dir(root: Path | str) -> Path:
    return Path(root) / UPDATES_DIR


def slots_dir(root: Path | str) -> Path:
    return updates_dir(root) / SLOTS_DIR


def active_path(root: Path | str) -> Path:
    return updates_dir(root) / ACTIVE_NAME


def state_path(root: Path | str) -> Path:
    return updates_dir(root) / STATE_NAME


def lock_path(root: Path | str) -> Path:
    return updates_dir(root) / LOCK_NAME


def slot_path(root: Path | str, slot_id: str) -> Path:
    if (
        not slot_id
        or slot_id in {".", ".."}
        or slot_id.strip(".") == ""
        or any(sep in slot_id for sep in ("/", "\\", ":"))
    ):
        raise ValueError(f"invalid slot id: {slot_id!r}")
    safe = "".join(c for c in slot_id if c.isalnum() or c in "._-")
    if not safe or safe != slot_id:
        raise ValueError(f"invalid slot id: {slot_id!r}")
    base = slots_dir(root).resolve()
    dest = (base / safe).resolve()
    try:
        dest.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"slot escapes install tree: {slot_id!r}") from exc
    return base / safe


def read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_active(root: Path | str) -> dict[str, Any] | None:
    return read_json(active_path(root))


def write_active(root: Path | str, data: dict) -> None:
    atomic_write_json(active_path(root), data)


def confirmed_version(root: Path | str) -> str | None:
    active = read_active(root)
    if not active:
        return None
    if not active.get("confirmed", False):
        return str(active.get("previous_version") or "") or None
    return str(active.get("version") or "") or None


def active_slot_id(root: Path | str) -> str | None:
    active = read_active(root)
    if not active:
        return None
    if active.get("confirmed", False):
        return str(active.get("slot") or "") or None
    prev = str(active.get("previous_slot") or "") or None
    return prev


def resolve_slot_dir(root: Path | str) -> Path | None:
    sid = active_slot_id(root)
    if not sid:
        return None
    path = slot_path(root, sid)
    return path if path.is_dir() else None


def new_slot_id(version: str) -> str:
    stamp = time.strftime("%Y%m%d%H%M%S")
    short = uuid.uuid4().hex[:8]
    ver = "".join(c if c.isalnum() or c in "._-" else "_" for c in version)
    return f"{ver}-{stamp}-{short}"


def _normalize_rel(rel: str) -> str:
    """Normalize a relative path. Do not use str.lstrip('./'): that strips every dot."""
    norm = rel.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    return norm.lower()


def is_zip_service_path(rel: str) -> bool:
    """Records that belong to the full-install ZIP, not to files inside a version slot."""
    norm = _normalize_rel(rel)
    return norm == ".updates" or norm.startswith(".updates/")


def is_user_path(rel: str) -> bool:
    norm = _normalize_rel(rel)
    if not norm or norm.startswith("../") or "/../" in f"/{norm}/":
        return True
    base = norm.rsplit("/", 1)[-1]
    skip_names = {name.lower() for name in USER_SKIP_NAMES}
    skip_dirs = {name.lower() for name in USER_SKIP_DIRS}
    if base in skip_names or base.startswith(".env"):
        return True
    top = norm.split("/", 1)[0]
    if top in skip_dirs or is_zip_service_path(norm):
        return True
    if norm.endswith((".db", ".db-wal", ".db-shm")):
        return True
    return False


def list_dist_files(slot_dir: Path) -> list[str]:
    """Relative file paths under a slot that belong to the distribution."""
    out: list[str] = []
    if not slot_dir.is_dir():
        return out
    for path in slot_dir.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(slot_dir).as_posix()
        if is_user_path(rel):
            continue
        out.append(rel)
    return sorted(out)
