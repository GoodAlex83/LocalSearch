"""Update prompts shared by the window, the tray, and a manual check."""

from __future__ import annotations

import json
import threading
from pathlib import Path

_CRITICAL = {"switching", "probing", "confirmed"}


def installed_display_version(package_version: str, config_version: str | None = None) -> str:
    """Version shown in the title, tray, and update dialog."""
    import sys

    frozen = bool(getattr(sys, "frozen", False))
    confirmed = None
    if frozen:
        from app.update.slots import confirmed_version, install_root_from_exe

        confirmed = confirmed_version(install_root_from_exe())
    return ui_version(
        frozen=frozen,
        package_version=package_version,
        confirmed=confirmed,
        config_version=config_version,
    )


def ui_version(
    *,
    frozen: bool,
    package_version: str,
    confirmed: str | None,
    config_version: str | None = None,
) -> str:
    """Installed builds show the confirmed slot. A source run shows the package."""
    if frozen and confirmed:
        return confirmed
    if not frozen:
        return (package_version or config_version or "").strip()
    return (config_version or package_version or "").strip()


def search_available(phase: str) -> bool:
    """Search stays usable until the app must restart onto the new slot."""
    return phase not in _CRITICAL


def cancel_allowed(phase: str) -> bool:
    """Cancellation stays available until the slot switch starts."""
    return phase not in _CRITICAL and phase not in {"done", "failed"}


def format_progress(*, phase: str, transferred: int, total: int, mode: str) -> str:
    kind = "частковий" if mode == "partial" else "повний"
    if search_available(phase):
        tail = "Пошук доступний."
    else:
        tail = "Потрібен перезапуск."
    return f"{phase}: {int(transferred)} / {int(total)} байт, пакет {kind}. {tail}"


def request_cancel(work: Path) -> None:
    """Ask the updater to stop before the slot switch."""
    path = Path(work) / "cancel.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"cancel": True}), encoding="utf-8")


def cancel_requested(work: Path) -> bool:
    return (Path(work) / "cancel.json").is_file()


def read_progress(work: Path) -> dict:
    path = Path(work) / "progress.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def decision_result(choice: str) -> str:
    """Map a dialog button to postponed, declined, or accepted."""
    if choice == "download":
        return "accepted"
    if choice == "later":
        return "postponed"
    if choice == "skip":
        return "declined"
    return "error"


class UpdateCoordinator:
    """One check at a time, and a remembered skip for a single version."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self._lock = threading.Lock()
        self._inflight = False

    def begin_check(self) -> bool:
        with self._lock:
            if self._inflight:
                return False
            self._inflight = True
            return True

    def end_check(self) -> None:
        with self._lock:
            self._inflight = False

    def _skip_path(self) -> Path:
        return self.state_dir / "skipped_update.json"

    def skip(self, version: str) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._skip_path().write_text(
            json.dumps({"version": version}, ensure_ascii=False),
            encoding="utf-8",
        )

    def is_skipped(self, version: str) -> bool:
        path = self._skip_path()
        if not path.is_file():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        return str(data.get("version") or "") == version

    def decide(self, choice: str, version: str) -> str:
        result = decision_result(choice)
        if result == "declined":
            self.skip(version)
        return result
