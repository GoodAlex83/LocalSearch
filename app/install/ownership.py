"""Decide which directories belong to LocalSearch before any file is removed."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

PRODUCT = "LocalSearch"
MARKER_NAME = "install_marker.json"
INVENTORY_NAME = "installed_files.json"

# Files and directories a legacy install is allowed to remove when no inventory exists.
LEGACY_FILES = frozenset(
    {
        "LocalSearch.exe",
        "LocalSearchAgent.exe",
        "LocalSearchIndexer.exe",
        "Updater.exe",
        "version.json",
    }
)
LEGACY_DIRS = frozenset({"_internal", ".updates"})


class InstallTargetError(ValueError):
    def __init__(self, message: str, *, suggestion: str | None = None) -> None:
        super().__init__(message)
        self.suggestion = suggestion


def _is_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    if os.name != "nt" or not path.exists():
        return False
    import ctypes

    FILE_ATTRIBUTE_REPARSE_POINT = 0x400
    attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
    if attrs == 0xFFFFFFFF:
        return False
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def canonicalize(path: str | Path) -> Path:
    raw = Path(os.path.abspath(os.path.expandvars(str(path))))
    if _is_reparse(raw):
        raise InstallTargetError(
            "Шлях є junction або symlink. Вкажіть звичайну папку без переходів."
        )
    return raw


def forbidden_reason(path: Path) -> str | None:
    anchor = Path(path.anchor)
    if path == anchor or path.parent == path:
        return "корінь диска"
    windir = Path(os.environ.get("WINDIR") or r"C:\Windows")
    blocked = [
        windir,
        Path(os.environ.get("ProgramFiles") or r"C:\Program Files"),
        Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"),
    ]
    for base in blocked:
        try:
            path.resolve().relative_to(base.resolve())
        except (OSError, ValueError):
            continue
        return f"системний каталог ({base})"
    try:
        if path.resolve() == Path.home().resolve():
            return "корінь профілю користувача"
    except OSError:
        pass
    return None


def read_marker(root: Path) -> dict | None:
    path = root / MARKER_NAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def is_known_product(root: Path) -> bool:
    marker = read_marker(root)
    if marker and marker.get("product") == PRODUCT and str(marker.get("install_id") or "").strip():
        recorded = str(marker.get("install_dir") or "")
        if recorded and os.path.normcase(os.path.abspath(recorded)) != os.path.normcase(str(root)):
            return False
        return True
    if (root / "LocalSearch.exe").is_file() and (
        (root / "_internal").is_dir() or (root / ".updates").is_dir()
    ):
        return True
    return False


def validate_product_dir(path: str | Path) -> Path:
    """Reject anything that is not a recognized LocalSearch install. No deletions."""
    root = canonicalize(path)
    if not root.is_dir():
        raise InstallTargetError(f"Папка не існує: {root}")
    reason = forbidden_reason(root)
    if reason:
        raise InstallTargetError(f"Операцію заборонено: {reason}.")
    if not is_known_product(root):
        suggestion = root / PRODUCT
        raise InstallTargetError(
            "Папка не є встановленням LocalSearch. "
            f"Щоб не зачепити чужі файли, використайте окрему підпапку: {suggestion}",
            suggestion=str(suggestion),
        )
    return root


def write_install_marker(root: Path, *, version: str, install_id: str | None = None) -> str:
    ident = install_id or str(uuid.uuid4())
    payload = {
        "product": PRODUCT,
        "install_id": ident,
        "install_dir": str(root.resolve()),
        "version": version,
    }
    (root / MARKER_NAME).write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return ident


def write_inventory(root: Path, relative_files: list[str]) -> None:
    clean: list[str] = []
    for rel in relative_files:
        norm = rel.replace("\\", "/").lstrip("/")
        if not norm or norm.startswith("../") or "/../" in f"/{norm}/":
            continue
        clean.append(norm)
    (root / INVENTORY_NAME).write_text(
        json.dumps({"files": sorted(set(clean))}, indent=2) + "\n",
        encoding="utf-8",
    )


def _under(root: Path, rel: str) -> Path | None:
    norm = rel.replace("\\", "/").lstrip("/")
    if not norm or norm.startswith("../") or "/../" in f"/{norm}/":
        return None
    dest = root.joinpath(*norm.split("/"))
    try:
        dest.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    if _is_reparse(dest):
        return None
    return dest


def removal_plan(root: Path, *, wipe_data: bool, profile: Path | None, database_path: str | None) -> tuple[list[Path], list[str]]:
    """Return paths to delete and human-readable notes. Foreign files are absent."""
    notes: list[str] = []
    targets: list[Path] = []
    inventory_path = root / INVENTORY_NAME
    listed = False
    if inventory_path.is_file():
        try:
            data = json.loads(inventory_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        files = data.get("files") if isinstance(data, dict) else None
        if isinstance(files, list):
            listed = True
            for rel in files:
                dest = _under(root, str(rel))
                if dest is not None and dest.exists():
                    targets.append(dest)
            marker = root / MARKER_NAME
            if marker.is_file():
                targets.append(marker)
            targets.append(inventory_path)
    if not listed:
        for name in LEGACY_FILES:
            path = root / name
            if path.is_file() and not _is_reparse(path):
                targets.append(path)
        for name in LEGACY_DIRS:
            path = root / name
            if path.is_dir() and not _is_reparse(path):
                targets.append(path)
        marker = root / MARKER_NAME
        if marker.is_file():
            targets.append(marker)

    if wipe_data:
        notes.append("Буде стерто лише дані профілю LocalSearch (конфіг, журнал, база в профілі).")
        prof = profile
        if prof is not None and prof.is_dir() and not _is_reparse(prof):
            for name in ("config.json", "config.json.bak", "install_record.json"):
                candidate = prof / name
                if candidate.is_file():
                    targets.append(candidate)
            for folder in ("logs", "data"):
                candidate = prof / folder
                if candidate.is_dir() and not _is_reparse(candidate):
                    targets.append(candidate)
        if database_path:
            db = Path(database_path)
            try:
                db.resolve().relative_to(prof.resolve() if prof is not None else db.resolve())
                inside_profile = prof is not None
            except (OSError, ValueError):
                inside_profile = False
            if db.is_file() and not inside_profile:
                notes.append(f"Зовнішню базу не чіпаємо: {db}")
    else:
        notes.append("Дані профілю та сторонні файли в папці встановлення залишаються.")
    # Unique, files before their parent dirs would be wrong; caller deletes dirs via rmtree.
    uniq: list[Path] = []
    seen: set[str] = set()
    for path in targets:
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(path)
    return uniq, notes


def _remove_path(path: Path) -> None:
    if _is_reparse(path):
        raise OSError(f"відмова видаляти junction/symlink: {path}")
    if path.is_dir():
        for child in list(path.iterdir()):
            _remove_path(child)
        path.rmdir()
        return
    path.unlink()


def delete_planned(paths: list[Path]) -> list[str]:
    errors: list[str] = []
    for path in paths:
        if not path.exists():
            continue
        try:
            _remove_path(path)
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    return errors
