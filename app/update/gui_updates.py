"""Qt helpers for checking/applying LocalSearch updates from the GUI."""

from __future__ import annotations

import logging
import sys
import threading
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QMessageBox, QProgressDialog, QWidget

from app.core.config import AppConfig, save_config
from app.update.update_channel import (
    resolve_installer_object_url,
    resolve_installer_page_url,
    resolve_update_base_url,
    updates_configured,
)
from app.update.updater import PortableUpdater

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


class UpdateCheckSignals(QObject):
    found = Signal(dict)
    none = Signal()
    error = Signal(str)


class UpdateApplySignals(QObject):
    """Marshal download/apply progress onto the Qt UI thread."""

    progress = Signal(str, int, str)  # phase, percent, message
    failed = Signal(str)
    ready = Signal(str)  # zip_path


def should_check_updates(config: AppConfig) -> bool:
    if updates_configured(config.as_update_config()):
        return True
    # Frozen builds still attempt a check when defaults can resolve a channel.
    return bool(getattr(sys, "frozen", False)) and bool(
        resolve_update_base_url(config.as_update_config())
    )


def format_manifest_notes(manifest: dict) -> str:
    notes = str(manifest.get("release_notes") or "").strip()
    history = manifest.get("history") or []
    lines = [notes] if notes else []
    if isinstance(history, list) and history:
        lines.append("")
        lines.append("Історія:")
        for item in history[:5]:
            if not isinstance(item, dict):
                continue
            lines.append(
                f"  • {item.get('version', '?')} ({item.get('date', '—')}): "
                f"{item.get('notes', '')}"
            )
    return "\n".join(lines).strip() or "Доступне нове оновлення."


def check_updates_async(config: AppConfig, signals: UpdateCheckSignals) -> None:
    def worker() -> None:
        try:
            updater = PortableUpdater(config=config.as_update_config())
            current = config.version or "0.0.0"
            manifest = updater.check_update(current)
            if manifest:
                signals.found.emit(manifest)
            else:
                signals.none.emit()
        except Exception as exc:  # noqa: BLE001
            signals.error.emit(str(exc))

    threading.Thread(target=worker, daemon=True, name="UpdateCheck").start()


def prompt_and_apply_update(
    parent: QWidget,
    config: AppConfig,
    manifest: dict,
    *,
    also_start_agent: bool = False,
) -> bool:
    """Show update prompt. Returns True if user accepted install, False if declined."""
    version = str(manifest.get("version") or "?")
    body = format_manifest_notes(manifest)
    reply = QMessageBox.question(
        parent,
        f"Оновлення {version}",
        f"Доступна версія {version} (зараз {config.version or '?'}).\n\n"
        f"{body}\n\nЗавантажити і встановити зараз?",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
    )
    if reply != QMessageBox.StandardButton.Yes:
        return False

    progress = QProgressDialog("Завантаження оновлення…", "Скасувати", 0, 100, parent)
    progress.setWindowTitle("LocalSearch — оновлення")
    progress.setMinimumDuration(0)
    progress.setValue(0)
    progress.setAutoClose(False)
    progress.setAutoReset(False)
    progress.show()

    updater = PortableUpdater(config=config.as_update_config())
    cancelled = {"v": False}
    signals = UpdateApplySignals(parent)

    def on_cancel() -> None:
        cancelled["v"] = True

    progress.canceled.connect(on_cancel)

    def on_progress_ui(phase: str, percent: int, message: str) -> None:
        if cancelled["v"]:
            return
        progress.setLabelText(message or phase)
        progress.setValue(max(0, min(100, int(percent))))

    def on_failed(msg: str) -> None:
        progress.close()
        if not cancelled["v"]:
            QMessageBox.warning(parent, "Оновлення", msg or "Не вдалося завантажити оновлення.")

    def on_ready(zip_path: str) -> None:
        if cancelled["v"]:
            progress.close()
            return
        # Persist new version + URL before restart
        config.version = version
        config.update_base_url = resolve_update_base_url(config.as_update_config())
        config.update_channel = "https"
        try:
            save_config(config)
        except Exception:
            logger.exception("Failed to save config before update")
        try:
            import json
            from pathlib import Path

            vpath = Path(updater.base_dir) / "version.json"
            vpath.write_text(
                json.dumps(manifest, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass
        progress.setValue(95)
        progress.setLabelText("Встановлення і перезапуск…")

        def apply_worker() -> None:
            def report(phase: str, percent: int, message: str = "", *_a) -> None:
                signals.progress.emit(phase, int(percent), message or phase)

            try:
                updater.apply_update_and_restart(
                    zip_path,
                    "LocalSearch.exe",
                    also_start_agent=also_start_agent,
                    on_progress=report,
                )
            except Exception as exc:  # noqa: BLE001
                signals.failed.emit(str(exc))

        threading.Thread(target=apply_worker, daemon=True, name="UpdateApplyInstall").start()

    signals.progress.connect(on_progress_ui)
    signals.failed.connect(on_failed)
    signals.ready.connect(on_ready)

    def worker() -> None:
        def report(phase: str, percent: int, message: str = "", *_a) -> None:
            signals.progress.emit(phase, int(percent), message or phase)

        zip_path = updater.download_and_verify(manifest, on_progress=report)
        if cancelled["v"]:
            signals.failed.emit("")
            return
        if not zip_path:
            signals.failed.emit("Не вдалося завантажити оновлення.")
            return
        signals.ready.emit(zip_path)

    threading.Thread(target=worker, daemon=True, name="UpdateApply").start()
    return True


def open_installer_download_page(config: AppConfig) -> None:
    page = resolve_installer_page_url(config.as_update_config())
    direct = resolve_installer_object_url(config.as_update_config())
    url = page or direct
    if not url:
        return
    QDesktopServices.openUrl(QUrl(url))
