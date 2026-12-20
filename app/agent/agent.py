"""LocalSearch background tray agent."""

from __future__ import annotations

import atexit
import logging
import os
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QMessageBox

from app.agent.autostart import disable_autostart, enable_autostart, is_autostart_enabled
from app.agent.hotkeys import GlobalHotkey
from app.agent.watcher import DebouncedRootWatcher
from app.core import database as db
from app.gui.single_instance import is_quit_command
from app.core.config import (
    get_app_data_dir,
    get_lock_path,
    load_config,
    update_config_fields,
)
from app.indexer.indexer import is_indexer_running
from app.utils.app_icon import app_icon, apply_app_icon
from app.utils.logging_utils import setup_logging
from app.utils.windows_utils import (
    is_pid_alive,
    set_process_below_normal_priority,
    start_agent_process,
    start_gui_process,
    start_indexer_process,
)

logger = logging.getLogger("localsearch.agent")

AGENT_LOCK = "agent.lock"
AGENT_SERVER_NAME = "LocalSearchAgentSingleInstance"


def _agent_lock_path() -> Path:
    return get_app_data_dir() / AGENT_LOCK


def _acquire_agent_lock() -> bool:
    path = _agent_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            pid = int(path.read_text(encoding="utf-8").strip() or "0")
        except ValueError:
            pid = 0
        if pid and _pid_running(pid):
            return False
        path.unlink(missing_ok=True)
    path.write_text(str(os.getpid()), encoding="utf-8")
    atexit.register(_release_agent_lock)
    return True


def _release_agent_lock() -> None:
    path = _agent_lock_path()
    try:
        if path.exists() and path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            path.unlink(missing_ok=True)
    except OSError:
        pass


def _pid_running(pid: int) -> bool:
    return is_pid_alive(pid)


class AgentApp:
    def __init__(self) -> None:
        self.config = load_config()
        set_process_below_normal_priority()
        self._last_scan_ts = 0.0
        self._hotkey = GlobalHotkey(hotkey_id=42)
        self._watcher: DebouncedRootWatcher | None = None
        self._usn_timer: QTimer | None = None
        self._usn_active = False
        self._usn_worker_lock = threading.Lock()
        self._update_check_busy = False
        self._pending_update_manifest: dict | None = None
        self._update_timer: QTimer | None = None

        self.app = QApplication(sys.argv)
        self.app.setQuitOnLastWindowClosed(False)
        self.app.setApplicationName("LocalSearchAgent")
        apply_app_icon(self.app)
        self._apply_appearance()
        from app.gui.styles import watch_system_theme

        watch_system_theme(self.app, self._apply_appearance)

        if not QSystemTrayIcon.isSystemTrayAvailable():
            QMessageBox.critical(None, "LocalSearch", "System tray is not available.")
            raise SystemExit(1)

        self.tray = QSystemTrayIcon(app_icon(), self.app)
        self.tray.setToolTip(self._versioned_tooltip())
        menu = QMenu()
        act_show = QAction("Показати пошук", menu)
        act_show.triggered.connect(self.show_search)
        act_scan = QAction("Оновити індекс зараз", menu)
        act_scan.triggered.connect(lambda: self.request_scan(force=True))
        act_updates = QAction("Перевірити оновлення…", menu)
        act_updates.triggered.connect(lambda: self.check_updates_now(silent=False))
        self.act_auto = QAction("Автоіндексація", menu)
        self.act_auto.setCheckable(True)
        self.act_auto.setChecked(True)
        self.act_watch = QAction("Слідкувати за файлами", menu)
        self.act_watch.setCheckable(True)
        self.act_watch.setChecked(self.config.agent_watcher_enabled)
        self.act_watch.toggled.connect(self._toggle_watcher)
        act_restart = QAction("Перезапуск", menu)
        act_restart.triggered.connect(self.restart)
        act_quit = QAction("Вихід", menu)
        act_quit.triggered.connect(self.shutdown)
        menu.addAction(act_show)
        menu.addAction(act_scan)
        menu.addAction(act_updates)
        menu.addSeparator()
        menu.addAction(self.act_auto)
        menu.addAction(self.act_watch)
        menu.addSeparator()
        menu.addAction(act_restart)
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.messageClicked.connect(self._on_update_balloon_clicked)
        self.tray.show()

        self._register_hotkey()

        # Periodic scan
        interval_ms = max(5, int(self.config.agent_scan_interval_minutes)) * 60 * 1000
        self._scan_timer = QTimer()
        self._scan_timer.setInterval(interval_ms)
        self._scan_timer.timeout.connect(lambda: self.request_scan(force=False))
        self._scan_timer.start()

        self._start_watcher()
        self._start_usn_poller()
        self._start_update_timer()
        self._ipc_server: QLocalServer | None = None
        self._start_ipc_server()
        # Soft delayed first scan after startup (avoid boot storm)
        QTimer.singleShot(15_000, lambda: self.request_scan(force=False))
        # App update check shortly after start (if due)
        QTimer.singleShot(45_000, lambda: self._maybe_daily_update_check())

        active = self._hotkey.active_spec or self.config.agent_hotkey
        self.tray.showMessage(
            "LocalSearch",
            f"Агент запущено. Гаряча клавіша: {active}",
            QSystemTrayIcon.MessageIcon.Information,
            3000,
        )

    def _register_hotkey(self) -> None:
        wanted = self.config.agent_hotkey
        ok = self._hotkey.register(wanted, self.show_search)
        active = self._hotkey.active_spec
        if not ok:
            self.tray.showMessage(
                "LocalSearch",
                f"Не вдалося зареєструвати клавішу {wanted} (зайнята іншою програмою)",
                QSystemTrayIcon.MessageIcon.Warning,
                5000,
            )
            return
        if active and active.lower() != wanted.strip().lower():
            try:
                self.config = update_config_fields({"agent_hotkey": active})
            except OSError:
                self.config.agent_hotkey = active
                logger.debug("Could not persist fallback hotkey", exc_info=True)
            logger.warning("Hotkey fallback: %s → %s", wanted, active)
        self.tray.setToolTip(self._versioned_tooltip(hotkey=active))

    def _app_version(self) -> str:
        from app import __version__ as pkg_version
        from app.update.session import installed_display_version

        return installed_display_version(pkg_version, getattr(self.config, "version", None))

    def _versioned_tooltip(self, *, hotkey: str | None = None) -> str:
        ver = self._app_version()
        base = f"LocalSearch v{ver}" if ver else "LocalSearch"
        if hotkey:
            return f"{base} — {hotkey}"
        return f"{base} — фоновий агент"

    def _usn_live_healthy(self) -> bool:
        if not getattr(self.config, "ntfs_usn_live", False):
            return False
        try:
            from app.indexer.mft_service import is_helper_running

            ok = bool(is_helper_running())
            if ok:
                self._usn_active = True
            return ok
        except Exception:
            return False

    def _full_reconcile_due(self) -> bool:
        """True if a rare full reconcile should run while USN is healthy."""
        hours = int(getattr(self.config, "agent_usn_reconcile_hours", 24) or 0)
        if hours <= 0:
            return False
        try:
            cfg = load_config()
            db.ensure_db(cfg.resolved_database_path())
            with db.db_connection(cfg.resolved_database_path(), readonly=True) as conn:
                raw = db.get_meta(conn, "last_full_reconcile_ts") or "0"
            last = float(raw)
        except Exception:
            last = 0.0
        return (time.time() - last) >= hours * 3600

    def _mark_full_reconcile(self) -> None:
        try:
            cfg = load_config()
            path = cfg.resolved_database_path()
            db.ensure_db(path)
            with db.db_connection(path) as conn:
                db.set_meta(conn, "last_full_reconcile_ts", str(time.time()))
                conn.commit()
        except Exception:
            logger.debug("Could not persist last_full_reconcile_ts", exc_info=True)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.show_search()

    def show_search(self) -> None:
        logger.info("Show search requested")
        try:
            from app.gui.single_instance import (
                allow_set_foreground,
                try_notify_existing_instance,
            )

            allow_set_foreground()
            # Prefer waking the already-running (often hidden) GUI — no second process.
            if try_notify_existing_instance():
                return
            start_gui_process(show=True)
        except OSError:
            logger.exception("Failed to start GUI")
        except Exception:
            logger.exception("Show search failed; falling back to start GUI")
            try:
                start_gui_process(show=True)
            except OSError:
                logger.exception("Failed to start GUI")

    def _start_update_timer(self) -> None:
        hours = max(1, int(getattr(self.config, "agent_update_check_hours", 24) or 24))
        if self._update_timer is None:
            self._update_timer = QTimer()
            self._update_timer.timeout.connect(self._maybe_daily_update_check)
        self._update_timer.setInterval(hours * 60 * 60 * 1000)
        self._update_timer.start()

    def _update_check_due(self) -> bool:
        hours = max(1, int(getattr(self.config, "agent_update_check_hours", 24) or 24))
        last = float(getattr(self.config, "last_app_update_check_ts", 0) or 0)
        if last <= 0:
            return True
        return (time.time() - last) >= hours * 3600

    def _mark_update_checked(self) -> None:
        now = time.time()
        try:
            self.config = update_config_fields({"last_app_update_check_ts": now})
        except OSError:
            self.config.last_app_update_check_ts = now
            logger.debug("Could not persist last_app_update_check_ts", exc_info=True)

    def _maybe_daily_update_check(self) -> None:
        if not self._update_check_due():
            logger.debug("App update check not due yet")
            return
        self.check_updates_now(silent=True)

    def check_updates_now(self, *, silent: bool = False) -> None:
        from app.update.gui_updates import (
            UpdateCheckSignals,
            check_updates_async,
            prompt_and_apply_update,
            should_check_updates,
        )

        self.config = load_config()
        ver = self._app_version()
        if ver:
            self.config.version = ver
        if not should_check_updates(self.config):
            if not silent:
                QMessageBox.information(
                    None,
                    "Оновлення",
                    "Канал оновлень не налаштовано.",
                )
            return
        if self._update_check_busy:
            return
        self._update_check_busy = True
        signals = UpdateCheckSignals(self.app)

        def on_found(manifest: dict) -> None:
            self._update_check_busy = False
            self._mark_update_checked()
            version = str(manifest.get("version") or "").strip()
            dismissed = str(
                getattr(self.config, "dismissed_update_version", "") or ""
            ).strip()
            if silent and version and version == dismissed:
                logger.info("Update %s already dismissed — skip balloon", version)
                return
            self._pending_update_manifest = manifest
            if silent:
                self.tray.showMessage(
                    "LocalSearch — є оновлення",
                    f"Доступна версія {version} (зараз {self._app_version() or '?'}).\n"
                    "Натисніть це повідомлення, щоб встановити.",
                    QSystemTrayIcon.MessageIcon.Information,
                    12_000,
                )
                return
            self._prompt_install_update(manifest)

        def on_none() -> None:
            self._update_check_busy = False
            self._mark_update_checked()
            self._pending_update_manifest = None
            if not silent:
                QMessageBox.information(
                    None,
                    "Оновлення",
                    f"Встановлена актуальна версія ({self._app_version() or '?'}).",
                )

        def on_error(msg: str) -> None:
            self._update_check_busy = False
            logger.warning("Agent update check failed: %s", msg)
            if not silent:
                QMessageBox.warning(None, "Оновлення", f"Перевірка не вдалася:\n{msg}")

        signals.found.connect(on_found)
        signals.none.connect(on_none)
        signals.error.connect(on_error)
        check_updates_async(self.config, signals)

    def _prompt_install_update(self, manifest: dict) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QWidget

        from app.update.gui_updates import prompt_and_apply_update

        version = str(manifest.get("version") or "").strip()
        parent = QApplication.activeWindow()
        if parent is None:
            parent = QWidget()
            parent.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        accepted = prompt_and_apply_update(
            parent,
            self.config,
            manifest,
            also_start_agent=True,
        )
        if not accepted and version:
            try:
                self.config = update_config_fields({"dismissed_update_version": version})
            except OSError:
                self.config.dismissed_update_version = version
        elif accepted:
            try:
                self.config = update_config_fields({"dismissed_update_version": ""})
            except OSError:
                self.config.dismissed_update_version = ""
            self._pending_update_manifest = None

    def _on_update_balloon_clicked(self) -> None:
        manifest = self._pending_update_manifest
        if not manifest:
            return
        self._prompt_install_update(manifest)

    def request_scan(self, *, force: bool = False) -> bool:
        if not self.act_auto.isChecked() and not force:
            return False
        if is_indexer_running():
            logger.debug("Indexer busy — skip agent scan")
            return False
        now = time.monotonic()
        cooldown = max(30, int(self.config.agent_scan_cooldown_seconds))
        if not force and (now - self._last_scan_ts) < cooldown:
            logger.debug("Scan cooldown active")
            return False
        # USN live: skip routine full walks; only rare reconcile or force.
        if not force and self._usn_live_healthy():
            if not self._full_reconcile_due():
                logger.debug("USN live healthy — skip full agent scan")
                return False
            logger.info("USN live — starting rare full reconcile")
        try:
            start_indexer_process(rebuild=False)
            self._last_scan_ts = now
            self._mark_full_reconcile()
            logger.info("Agent spawned indexer scan")
            return True
        except OSError:
            logger.exception("Failed to spawn indexer")
            return False

    def _roots(self) -> list[str]:
        cfg = load_config()
        db.ensure_db(cfg.resolved_database_path())
        with db.db_connection(cfg.resolved_database_path(), readonly=True) as conn:
            return [r.path for r in db.list_scan_roots(conn, enabled_only=True)]

    def _start_watcher(self) -> None:
        if self._watcher:
            self._watcher.stop()
            self._watcher = None
        if not self.config.agent_watcher_enabled or not self.act_watch.isChecked():
            return
        # When elevated USN helper is healthy, skip watchdog entirely (Everything-like idle).
        if getattr(self.config, "ntfs_usn_live", False):
            try:
                from app.indexer.mft_service import is_helper_running

                if is_helper_running():
                    self._usn_active = True
                    logger.info(
                        "USN helper running — skipping DebouncedRootWatcher "
                        "(targeted updates from USN queue only)"
                    )
                    return
            except Exception:
                self._usn_active = False
        roots = self._roots()
        self._watcher = DebouncedRootWatcher(
            roots,
            debounce_seconds=self.config.agent_watcher_debounce_seconds,
            on_change=self._on_watcher_change,
            excluded_directories=self.config.excluded_directories,
            excluded_extensions=self.config.excluded_extensions,
            excluded_patterns=self.config.excluded_patterns,
        )
        self._watcher.start()

    def _start_usn_poller(self) -> None:
        if self._usn_timer:
            self._usn_timer.stop()
            self._usn_timer = None
        if not getattr(self.config, "ntfs_usn_live", False):
            self._usn_active = False
            return
        self._usn_timer = QTimer()
        self._usn_timer.setInterval(3000)
        self._usn_timer.timeout.connect(self._poll_usn_queue)
        self._usn_timer.start()
        logger.info("USN queue poller started")

    def _poll_usn_queue(self) -> None:
        if not self.act_auto.isChecked():
            return
        if not getattr(self.config, "ntfs_usn_live", False):
            return
        worker_lock = getattr(self, "_usn_worker_lock", None)
        if worker_lock is not None and worker_lock.locked():
            return
        try:
            from app.indexer.mft_service import ack_queue, peek_queue
        except Exception:
            return
        events, line_count = peek_queue(max_items=300)
        if line_count == 0:
            return
        if not events:
            ack_queue(line_count)
            return
        has_reconcile = any(ev.get("op") == "reconcile" for ev in events)
        paths: list[str] = []
        seen: set[str] = set()
        for ev in events:
            path = ev.get("path")
            if not path or not isinstance(path, str) or path in seen:
                continue
            seen.add(path)
            paths.append(path)
        if not paths and not has_reconcile:
            ack_queue(line_count)
            return
        self._usn_active = True
        logger.info("USN queue: %d paths to reindex/delete (reconcile=%s)", len(paths), has_reconcile)
        if has_reconcile or len(paths) > 200:
            try:
                path = load_config().resolved_database_path()
                db.ensure_db(path)
                with db.db_connection(path) as conn:
                    db.set_meta(conn, "needs_reconcile", "1")
                    conn.commit()
            except Exception:
                logger.debug("Could not mark needs_reconcile", exc_info=True)
            started = self.request_scan(force=True)
            if started:
                ack_queue(line_count)
            else:
                logger.info("Reconcile scan did not start — keeping USN queue events for next poll")
            return
        if worker_lock is not None and not worker_lock.acquire(blocking=False):
            return
        try:
            threading.Thread(
                target=self._run_targeted_index,
                args=(paths, line_count),
                kwargs={"worker_lock": worker_lock},
                daemon=True,
                name="UsnTargetedIndexer",
            ).start()
        except Exception:
            if worker_lock is not None:
                worker_lock.release()
            raise

    def _on_watcher_change(self, paths: set[str] | None = None) -> None:
        if not self.act_auto.isChecked():
            return
        if not paths:
            self.request_scan(force=False)
            return

        logger.info("Watcher detected %d changed paths", len(paths))
        if len(paths) <= 200:
            import threading

            threading.Thread(
                target=self._run_targeted_index,
                args=(list(paths),),
                daemon=True,
                name="TargetedIndexer",
            ).start()
        else:
            self.request_scan(force=True)

    def _run_targeted_index(
        self,
        paths: list[str],
        queue_lines: int | None = None,
        *,
        worker_lock: threading.Lock | None = None,
    ) -> None:
        try:
            from app.indexer.indexer import Indexer, IndexerLock, IndexerLockError

            lock = IndexerLock()
            try:
                lock.acquire()
            except IndexerLockError:
                logger.info("Indexer is busy — leave queue events for the next poll")
                return
            failed = False
            try:
                cfg = load_config()
                indexer = Indexer(cfg)
                stats = indexer.index_files(paths)
                logger.info(
                    "Targeted index done: new=%d updated=%d deleted=%d unchanged=%d errors=%d",
                    stats.new,
                    stats.updated,
                    stats.deleted,
                    stats.unchanged,
                    stats.parse_errors,
                )
                if queue_lines:
                    from app.indexer.mft_service import ack_queue

                    ack_queue(queue_lines)
            except Exception:
                logger.exception("Targeted index failed, fallback to scan")
                failed = True
            finally:
                lock.release()
            if failed:
                self.request_scan(force=True)
        finally:
            if worker_lock is not None:
                worker_lock.release()

    def _toggle_watcher(self, enabled: bool) -> None:
        try:
            self.config = update_config_fields({"agent_watcher_enabled": enabled})
        except OSError:
            self.config.agent_watcher_enabled = enabled
            logger.debug("Could not persist agent_watcher_enabled", exc_info=True)
        self._start_watcher()

    def _apply_appearance(self) -> None:
        """Tray menu and update dialogs follow the GUI theme."""
        try:
            from app.gui.styles import apply_config_appearance

            self.app.setStyle("Fusion")
            apply_config_appearance(self.app, self.config)
        except Exception:
            logger.debug("Agent theme apply failed", exc_info=True)

    def reload_config(self) -> None:
        self.config = load_config()
        self._apply_appearance()
        self._register_hotkey()
        interval_ms = max(5, int(self.config.agent_scan_interval_minutes)) * 60 * 1000
        self._scan_timer.setInterval(interval_ms)
        self.act_watch.setChecked(self.config.agent_watcher_enabled)
        self._start_watcher()
        self._start_usn_poller()
        self._start_update_timer()

    def _start_ipc_server(self) -> None:
        try:
            QLocalServer.removeServer(AGENT_SERVER_NAME)
            server = QLocalServer(self.app)
            server.newConnection.connect(self._on_ipc_connection)
            if server.listen(AGENT_SERVER_NAME):
                self._ipc_server = server
            else:
                logger.warning("Agent IPC listen failed: %s", server.errorString())
        except Exception:  # noqa: BLE001
            logger.debug("Could not start agent IPC server", exc_info=True)

    def _on_ipc_connection(self) -> None:
        server = self._ipc_server
        if server is None:
            return
        while server.hasPendingConnections():
            sock = server.nextPendingConnection()
            if sock is None:
                continue
            sock.readyRead.connect(lambda s=sock: self._read_ipc(s))
            sock.disconnected.connect(sock.deleteLater)
            if sock.bytesAvailable() > 0:
                self._read_ipc(sock)

    def _read_ipc(self, sock) -> None:
        data = bytes(sock.readAll())
        if not data:
            return
        if is_quit_command(data):
            logger.info("Agent QUIT requested via IPC")
            sock.disconnectFromServer()
            self.shutdown()
            return
        sock.disconnectFromServer()

    def _close_ipc_server(self) -> None:
        server = getattr(self, "_ipc_server", None)
        self._ipc_server = None
        if server is None:
            return
        try:
            server.close()
        except Exception:  # noqa: BLE001
            pass

    def restart(self) -> None:
        """Quit this agent process and start a fresh one."""
        logger.info("Agent restart requested")
        try:
            self._close_ipc_server()
            self._hotkey.unregister()
            if self._watcher:
                self._watcher.stop()
                self._watcher = None
            if self._usn_timer:
                self._usn_timer.stop()
                self._usn_timer = None
            # Free the lock before spawn so the new instance can acquire it.
            _release_agent_lock()
            self.tray.hide()
            start_agent_process()
        except Exception:
            logger.exception("Failed to restart agent")
        self.app.quit()

    def shutdown(self) -> None:
        self._close_ipc_server()
        self._hotkey.unregister()
        if self._watcher:
            self._watcher.stop()
        if self._usn_timer:
            self._usn_timer.stop()
        _release_agent_lock()
        self.tray.hide()
        self.app.quit()

    def run(self) -> int:
        return self.app.exec()


def main(argv: list[str] | None = None) -> int:
    setup_logging("localsearch.agent", logfile="agent.log")
    logging.getLogger("app").setLevel(logging.INFO)

    if not _acquire_agent_lock():
        logger.info("Agent already running")
        # Still try to show GUI
        try:
            start_gui_process(show=True)
        except OSError:
            pass
        return 0

    # Sync autostart with config on start. Retarget only an existing entry
    # for this copy; a disabled (missing) value is not created here unless
    # the user left agent_autostart on in settings.
    cfg = load_config()
    try:
        from app.agent.autostart import (
            autostart_points_at_this_copy,
            retarget_autostart_if_ours,
        )

        retarget_autostart_if_ours()
        if cfg.agent_autostart and not is_autostart_enabled():
            enable_autostart()
        elif not cfg.agent_autostart and autostart_points_at_this_copy():
            disable_autostart()
    except Exception:
        logger.debug("Autostart sync failed", exc_info=True)

    agent = AgentApp()
    return agent.run()


if __name__ == "__main__":
    raise SystemExit(main())
