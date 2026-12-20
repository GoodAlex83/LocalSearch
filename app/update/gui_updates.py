"""Qt helpers for checking/applying LocalSearch updates from the GUI."""

from __future__ import annotations

import logging
import sys
import threading
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox, QProgressDialog, QWidget

from app.core.config import AppConfig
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
    ready = Signal(object)  # UpdatePlan


def should_check_updates(config: AppConfig) -> bool:
    if updates_configured(config.as_update_config()):
        return True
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


def _shown_version(config: AppConfig) -> str:
    from app import __version__ as pkg_version
    from app.update.session import installed_display_version

    return installed_display_version(pkg_version, getattr(config, "version", None)) or "0.0.0"


_COORDINATOR = None


def default_coordinator():
    global _COORDINATOR
    from app.core.config import get_app_data_dir
    from app.update.session import UpdateCoordinator

    if _COORDINATOR is None:
        _COORDINATOR = UpdateCoordinator(get_app_data_dir() / "updates")
    return _COORDINATOR


def check_updates_async(config: AppConfig, signals: UpdateCheckSignals) -> None:
    coordinator = default_coordinator()
    if not coordinator.begin_check():
        signals.error.emit("Перевірка вже виконується")
        return

    def worker() -> None:
        try:
            updater = PortableUpdater(config=config.as_update_config())
            current = _shown_version(config)
            try:
                manifest = updater.check_update(current)
            except Exception as exc:  # noqa: BLE001
                signals.error.emit(str(exc))
                return
            version = str((manifest or {}).get("version") or "")
            if manifest and coordinator.is_skipped(version):
                signals.none.emit()
                return
            if manifest:
                signals.found.emit(manifest)
            else:
                signals.none.emit()
        except Exception as exc:  # noqa: BLE001
            signals.error.emit(str(exc))
        finally:
            coordinator.end_check()

    threading.Thread(target=worker, daemon=True, name="UpdateCheck").start()


def prompt_and_apply_update(
    parent: QWidget,
    config: AppConfig,
    manifest: dict,
    *,
    also_start_agent: bool = False,
) -> bool:
    """Show update prompt with plan details. Returns True if user accepted."""
    from app.core.config import get_project_root
    from app.update.root_restore import restore_message, root_restore_reason

    restore = root_restore_reason(get_project_root())
    if restore:
        QMessageBox.information(parent, "Потрібен інсталятор", restore_message(restore))
        open_installer_download_page(config)
        return False

    coordinator = default_coordinator()
    if not coordinator.begin_check():
        QMessageBox.information(parent, "Оновлення", "Оновлення вже триває")
        return False

    version = str(manifest.get("version") or "?")
    current = _shown_version(config)
    updater = PortableUpdater(config=config.as_update_config())

    # Build plan before confirm so UI can show size/mode (hashing may take a moment)
    wait = QProgressDialog("Підготовка плану оновлення…", None, 0, 0, parent)
    wait.setWindowTitle("LocalSearch — оновлення")
    wait.setMinimumDuration(0)
    wait.setCancelButton(None)
    wait.show()

    plan_holder: dict = {"plan": None, "error": ""}

    def plan_worker() -> None:
        try:
            plan_holder["plan"] = updater.build_plan(manifest)
        except Exception as exc:  # noqa: BLE001
            plan_holder["error"] = str(exc)

    t = threading.Thread(target=plan_worker, daemon=True, name="UpdatePlan")
    t.start()
    while t.is_alive():
        from PySide6.QtWidgets import QApplication

        QApplication.processEvents()
        t.join(0.05)
    wait.close()

    if plan_holder["error"] or plan_holder["plan"] is None:
        coordinator.end_check()
        QMessageBox.warning(
            parent,
            "Оновлення",
            plan_holder["error"] or "Не вдалося побудувати план оновлення.",
        )
        return False

    plan = plan_holder["plan"]
    body = format_manifest_notes(manifest)
    from app.update.session import format_progress

    box = QMessageBox(parent)
    box.setWindowTitle(f"Оновлення {version}")
    box.setText(
        f"Поточна версія: {current}\n"
        f"Доступна версія: {version}\n\n"
        f"{plan.summary_uk()}\n\n"
        f"{format_progress(phase='ready', transferred=0, total=plan.download_bytes, mode=plan.mode)}\n\n"
        f"{body}"
    )
    download_btn = box.addButton("Завантажити", QMessageBox.ButtonRole.AcceptRole)
    later_btn = box.addButton("Пізніше", QMessageBox.ButtonRole.RejectRole)
    skip_btn = box.addButton("Пропустити цю версію", QMessageBox.ButtonRole.DestructiveRole)
    box.exec()
    clicked = box.clickedButton()
    if clicked is skip_btn:
        coordinator.decide("skip", version)
        coordinator.end_check()
        return False
    if clicked is later_btn or clicked is not download_btn:
        coordinator.end_check()
        return False

    from PySide6.QtCore import Qt, QTimer

    from app.update.session import cancel_allowed, format_progress, read_progress, request_cancel

    progress = QProgressDialog("Запуск встановлення…", "Скасувати", 0, 100, parent)
    progress.setWindowTitle("LocalSearch — оновлення")
    progress.setWindowModality(Qt.WindowModality.NonModal)
    progress.setMinimumDuration(0)
    progress.setValue(0)
    progress.setAutoClose(False)
    progress.setAutoReset(False)
    progress.setLabelText(
        format_progress(phase="ready", transferred=0, total=plan.download_bytes, mode=plan.mode)
    )
    progress.show()

    work_holder: dict = {"path": None}
    timer = QTimer(progress)

    def finish(message: str, *, failed: bool, offer_restart: bool = False) -> None:
        timer.stop()
        progress.close()
        coordinator.end_check()
        if failed and message:
            box = QMessageBox(parent)
            box.setWindowTitle("Оновлення")
            box.setIcon(QMessageBox.Icon.Warning)
            box.setText(message)
            retry = box.addButton("Повторити", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("Закрити", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is retry:
                prompt_and_apply_update(
                    parent, config, manifest, also_start_agent=also_start_agent
                )
            return
        if offer_restart:
            box = QMessageBox(parent)
            box.setWindowTitle("Оновлення")
            box.setText(message or "Оновлення встановлено.")
            now_btn = box.addButton("Перезапустити зараз", QMessageBox.ButtonRole.AcceptRole)
            later_btn = box.addButton("При виході", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is now_btn:
                from PySide6.QtWidgets import QApplication

                from app.gui.single_instance import release_gui_mutex
                from app.utils.windows_utils import start_agent_process, start_gui_process

                release_gui_mutex()
                try:
                    start_gui_process(show=False)
                except OSError:
                    logger.exception("Failed to restart GUI after update")
                if also_start_agent:
                    try:
                        start_agent_process()
                    except OSError:
                        logger.exception("Failed to restart agent after update")
                app = QApplication.instance()
                if app is not None:
                    app.quit()
            else:
                del later_btn
            return
        if message and not failed:
            QMessageBox.information(parent, "Оновлення", message)

    def on_cancel() -> None:
        data = read_progress(work_holder["path"]) if work_holder["path"] else {"phase": "ready"}
        phase = str(data.get("phase") or "ready")
        if not cancel_allowed(phase):
            progress.setLabelText("Перемикання вже почалося. Скасування вимкнено.")
            return
        if work_holder["path"] is not None:
            request_cancel(work_holder["path"])
        finish("Завантаження скасовано. Пошук лишається доступним.", failed=False)

    progress.canceled.connect(on_cancel)

    def poll() -> None:
        work = work_holder["path"]
        if work is None:
            return
        data = read_progress(work)
        phase = str(data.get("phase") or "downloading")
        transferred = int(data.get("transferred") or 0)
        total = int(data.get("total") or plan.download_bytes or 0)
        progress.setLabelText(
            format_progress(phase=phase, transferred=transferred, total=total, mode=plan.mode)
        )
        if data.get("percent") is not None:
            progress.setValue(max(0, min(100, int(data["percent"]))))
        if not cancel_allowed(phase):
            progress.setCancelButton(None)
        if phase == "done":
            finish(
                "Оновлення встановлено.",
                failed=False,
                offer_restart=True,
            )
        elif phase == "failed":
            journal = work / "journal.json"
            detail = str(data.get("message") or "Оновлення не встановлено.")
            if journal.is_file():
                detail = f"{detail}\nЖурнал: {journal}"
            finish(detail, failed=True)

    try:
        work_holder["path"] = updater.launch_updater(plan, also_start_agent=also_start_agent)
    except SystemExit:
        coordinator.end_check()
        raise
    except Exception as exc:  # noqa: BLE001
        finish(str(exc), failed=True)
        return False

    timer.timeout.connect(poll)
    timer.start(500)
    return True


def open_installer_download_page(config: AppConfig) -> None:
    page = resolve_installer_page_url(config.as_update_config())
    direct = resolve_installer_object_url(config.as_update_config())
    url = page or direct
    if not url:
        return
    QDesktopServices.openUrl(QUrl(url))
