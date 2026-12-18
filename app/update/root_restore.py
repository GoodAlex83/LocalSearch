"""Detect when the install root must be refreshed by the GitHub installer.

A slot update must not replace Updater.exe or the root _internal tree.
"""

from __future__ import annotations

import json
from pathlib import Path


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
    journals = []
    if updates.is_dir():
        journals.extend(updates.glob("work_*/journal.json"))
        journals.extend(updates.glob("work/*/journal.json"))
    journals.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    for path in journals[:8]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        needed = data.get("root_refresh_required") if isinstance(data, dict) else None
        if not needed:
            continue
        files = [str(item) for item in needed]
        installer = str(data.get("root_refresh_installer") or "")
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
