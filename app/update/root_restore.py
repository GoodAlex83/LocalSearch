"""Detect when the install root must be refreshed by the GitHub installer.

A slot update must not replace Updater.exe or the root _internal tree.
"""

from __future__ import annotations

import json
from pathlib import Path


def _safe_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _all_refreshed_after(root: Path, rel_files: list[str], since_mtime: float) -> bool:
    if not rel_files:
        return False
    for rel in rel_files:
        target = root / rel
        try:
            if not target.is_file() or target.stat().st_mtime <= since_mtime + 1.0:
                return False
        except OSError:
            return False
    return True


def root_restore_reason(install_root: Path) -> dict | None:
    """Return a restore notice, or None when an in-app slot update is enough.

    A source checkout without .updates is ignored so development runs stay quiet.
    """
    root = Path(install_root)
    updates = root / ".updates"
    updater = root / "Updater.exe"
    if not updates.is_dir() and not updater.is_file():
        return None

    missing: list[str] = []
    if updates.is_dir() and not updater.is_file():
        missing.append("Updater.exe")

    files: list[str] = []
    installer = ""
    journals: list[Path] = []
    if updates.is_dir():
        journals.extend(updates.glob("work_*/journal.json"))
        journals.extend(updates.glob("work/*/journal.json"))
    journals.extend(root.glob("update_*/journal.json"))
    journals.sort(key=_safe_mtime, reverse=True)
    for path in journals[:8]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        needed = data.get("root_refresh_required")
        if needed:
            needed_list = [str(item) for item in needed]
            if _all_refreshed_after(root, needed_list, _safe_mtime(path)):
                break
            files = needed_list
            installer = str(data.get("root_refresh_installer") or "")
            break
        if str(data.get("phase") or "") == "done":
            break

    if not missing and not files:
        return None
    if not installer:
        from app.update.update_channel import resolve_installer_object_url

        installer = resolve_installer_object_url()
    return {"missing": missing, "files": files, "installer": installer}


def restore_message(info: dict) -> str:
    lines: list[str] = []
    missing = info.get("missing") or []
    files = info.get("files") or []
    if missing:
        lines.append("У корені встановлення немає " + ", ".join(missing) + ".")
    if files:
        lines.append("Кореневі файли застаріли: " + ", ".join(files) + ".")
    lines.append(
        "Оновлення версії їх не замінює. Перевстановіть офіційний інсталятор GitHub. "
        "Профіль і база залишаються."
    )
    installer = str(info.get("installer") or "").strip()
    if installer:
        lines.append(installer)
    return "\n".join(lines)
