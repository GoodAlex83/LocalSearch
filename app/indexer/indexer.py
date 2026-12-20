"""Incremental filesystem indexer with single-instance lock."""

from __future__ import annotations

import argparse
import atexit
import logging
import os
import sys
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from pathlib import Path

from app.core.config import (
    AppConfig,
    get_lock_path,
    load_config,
)
from app.core import database as db
from app.core.models import (
    CONTENT_EXTENSIONS,
    ContentIndexStatus,
    FileRecord,
    ScanStats,
    document_type_for_extension,
)
from app.indexer.parsers import extract_text, get_parser
from app.indexer.scanner import ScannedFile, WalkState, iter_files
from app.utils.file_utils import (
    from_long_path,
    get_file_mtime_size,
    is_path_accessible,
    normalize_path,
    should_exclude_dir,
    should_exclude_file,
    to_long_path,
)
from app.utils.logging_utils import setup_logging
from app.utils.perf_metrics import (
    begin_indexer_perf,
    end_indexer_perf,
    get_active_perf,
)
from app.utils.windows_utils import is_pid_alive, set_process_below_normal_priority

logger = logging.getLogger("localsearch.indexer")

_COMMIT_EVERY = 500
_PROGRESS_INTERVAL = 3.0


@dataclass
class _ParseJob:
    scanned: ScannedFile
    existing: FileRecord | None
    doc_type: str
    root_id: int
    scan_id: int


def extract_content_job(
    filepath: str,
    extension: str,
    file_size: int,
    max_bytes: int,
) -> tuple[str, int, str | None]:
    """
    Worker-safe content extraction (no DB access).

    Returns (content, ContentIndexStatus.value, error).
    """
    if extension not in CONTENT_EXTENSIONS or get_parser(extension) is None:
        return "", ContentIndexStatus.SKIPPED_FORMAT.value, None
    if file_size > max_bytes:
        return "", ContentIndexStatus.SKIPPED_SIZE.value, "file_too_large"
    result = extract_text(filepath)
    if not result.success:
        return "", ContentIndexStatus.ERROR.value, (result.error or "parse_error")[:500]
    if result.metadata.get("empty_text"):
        return "", ContentIndexStatus.EMPTY.value, None
    text = result.text or ""
    if not text.strip():
        return "", ContentIndexStatus.EMPTY.value, None
    if len(text) > 2_000_000:
        text = text[:2_000_000]
    return text, ContentIndexStatus.INDEXED.value, None


class IndexerLockError(RuntimeError):
    pass


class IndexerLock:
    """PID-based single-instance lock for the indexer process."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or get_lock_path()
        self._held = False

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                pid = int(self.path.read_text(encoding="utf-8").strip() or "0")
            except ValueError:
                pid = 0
            if pid and _pid_is_running(pid):
                if pid == os.getpid():
                    return
                raise IndexerLockError(f"Indexer already running (pid={pid})")
            # Stale lock
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass

        self.path.write_text(str(os.getpid()), encoding="utf-8")
        self._held = True
        atexit.register(self.release)

    def release(self) -> None:
        if not self._held:
            return
        try:
            if self.path.exists():
                content = self.path.read_text(encoding="utf-8").strip()
                if content == str(os.getpid()):
                    self.path.unlink(missing_ok=True)
        except OSError:
            logger.debug("Failed to remove lock file", exc_info=True)
        self._held = False


def _pid_is_running(pid: int) -> bool:
    return is_pid_alive(pid)


def _same_path(left: str, right: str) -> bool:
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(
        os.path.normpath(right)
    )


def _path_under_root(path: str, root: str) -> bool:
    """True when path is root itself or a child. Drive roots like D:\\ must match."""
    path_n = os.path.normcase(os.path.normpath(path))
    root_n = os.path.normcase(os.path.normpath(root))
    if path_n == root_n:
        return True
    # "D:\\" already ends with a separator; do not append a second one.
    prefix = root_n.rstrip("\\/") + os.sep
    return path_n.startswith(prefix)


def is_indexer_running() -> bool:
    path = get_lock_path()
    if not path.exists():
        return False
    try:
        pid = int(path.read_text(encoding="utf-8").strip() or "0")
    except (ValueError, OSError):
        return False
    return _pid_is_running(pid)


class Indexer:
    def __init__(self, config: AppConfig | None = None) -> None:
        self.config = config or load_config()
        self.db_path = self.config.resolved_database_path()
        db.ensure_db(self.db_path)

    def run(
        self,
        *,
        rebuild: bool = False,
        root_id: int | None = None,
        metadata_backend: str | None = None,
    ) -> ScanStats:
        total = ScanStats()
        started = time.time()
        logger.info(
            "Indexer started rebuild=%s root_id=%s db=%s",
            rebuild,
            root_id,
            self.db_path,
        )
        begin_indexer_perf(
            "rebuild" if rebuild else "full_scan",
            rebuild=rebuild,
            root_id=root_id,
            workers=self.config.resolved_worker_threads(),
            db=str(self.db_path),
        )

        with db.db_connection(self.db_path) as conn:
            db.set_meta(conn, "indexer_status", "running")
            db.set_meta(conn, "indexer_pid", str(os.getpid()))
            db.set_meta(conn, "indexer_started", str(int(started)))
            db.set_meta(conn, "indexer_last_error", "")
            db.set_meta(conn, "indexer_files_scanned", "0")
            db.set_meta(conn, "indexer_total_files", "0")
            db.set_meta(conn, "indexer_new", "0")
            db.set_meta(conn, "indexer_updated", "0")
            db.set_meta(conn, "indexer_current_root", "")
            db.set_meta(conn, "indexer_phase", "indexing")
            db.set_meta(conn, "indexer_eta_seconds", "")
            db.set_meta(conn, "indexer_rate", "")
            conn.commit()

            if rebuild:
                if root_id is not None:
                    logger.info("Rebuild requested for root_id=%s — clearing that root only", root_id)
                    db.clear_files_for_root(conn, root_id)
                    db.update_scan_root_stats(
                        conn, root_id, file_count=0, error_count=0, last_scan_id=None
                    )
                else:
                    logger.info("Rebuild requested — clearing file index")
                    db.clear_all_files(conn)
                    for root in db.list_scan_roots(conn):
                        if root.id is not None:
                            db.update_scan_root_stats(
                                conn, root.id, file_count=0, error_count=0, last_scan_id=None
                            )

            roots = db.list_scan_roots(conn, enabled_only=True)
            if root_id is not None:
                roots = [r for r in roots if r.id == root_id]

            if not roots:
                logger.warning("No enabled scan roots")
                db.set_meta(conn, "indexer_status", "idle")
                db.set_meta(conn, "indexer_pid", "")
                db.set_meta(conn, "indexer_phase", "idle")
                db.set_meta(conn, "indexer_current_root", "")
                conn.commit()
                end_indexer_perf(
                    {
                        "files_scanned": 0,
                        "new": 0,
                        "updated": 0,
                        "unchanged": 0,
                        "deleted": 0,
                        "parse_errors": 0,
                    }
                )
                return total

            skip_paths = self._paths_to_skip()
            backend = (metadata_backend or getattr(self.config, "metadata_backend", "auto") or "auto").lower()
            if backend == "auto":
                backend = "mft" if getattr(self.config, "ntfs_fast_index", False) else "scandir"

            # Single-pass scan: estimate grand_total from previous scan records in DB (zero disk I/O overhead)
            grand_total = sum(r.file_count for r in roots if (r.file_count or 0) > 0)
            db.set_meta(conn, "indexer_total_files", str(grand_total))
            db.set_meta(conn, "indexer_files_scanned", "0")
            db.set_meta(conn, "indexer_phase", "indexing")
            db.set_meta(conn, "indexer_index_started", str(int(time.time())))
            conn.commit()

            if grand_total > 0:
                logger.info(
                    "Single-pass scan starting. Estimated total from previous scan: %d files",
                    grand_total,
                )
            else:
                logger.info("Single-pass scan starting for first time (no file count estimate)")

            try:
                for root in roots:
                    assert root.id is not None
                    self._write_progress(
                        conn,
                        current_root=root.path,
                        total=total,
                        total_files=grand_total,
                    )
                    stats = self._scan_root(
                        conn,
                        root.id,
                        root.path,
                        skip_paths,
                        total_so_far=total,
                        total_files=grand_total,
                        metadata_backend=backend,
                    )
                    total.files_scanned += stats.files_scanned
                    total.new += stats.new
                    total.updated += stats.updated
                    total.unchanged += stats.unchanged
                    total.deleted += stats.deleted
                    total.parse_errors += stats.parse_errors
                    total.permission_errors += stats.permission_errors
                    total.skipped += stats.skipped
                    self._write_progress(
                        conn,
                        current_root=root.path,
                        total=total,
                        total_files=grand_total,
                    )

                db.set_meta(conn, "last_successful_scan", str(int(time.time())))
                db.set_meta(conn, "needs_reconcile", "")
                db.set_meta(conn, "indexer_pid", "")
                try:
                    content_n = conn.execute(
                        "SELECT COUNT(*) FROM files WHERE content_indexed = 1"
                    ).fetchone()[0]
                    db.set_meta(conn, "stats_content_indexed_count", str(int(content_n)))
                except Exception:
                    pass
                self._write_progress(
                    conn,
                    current_root="",
                    total=total,
                    phase="idle",
                    status="idle",
                    total_files=grand_total,
                )
                db.wal_checkpoint(conn, "PASSIVE")
            except Exception as exc:
                logger.exception("Indexer failed")
                db.set_meta(conn, "indexer_status", "error")
                db.set_meta(conn, "indexer_last_error", str(exc)[:500])
                db.set_meta(conn, "indexer_pid", "")
                db.set_meta(conn, "indexer_phase", "error")
                conn.commit()
                raise
            finally:
                end_indexer_perf(
                    {
                        "files_scanned": total.files_scanned,
                        "new": total.new,
                        "updated": total.updated,
                        "unchanged": total.unchanged,
                        "deleted": total.deleted,
                        "parse_errors": total.parse_errors,
                    }
                )
        elapsed = time.time() - started
        logger.info(
            "Indexer finished in %.1fs: scanned=%d new=%d updated=%d unchanged=%d "
            "deleted=%d errors=%d",
            elapsed,
            total.files_scanned,
            total.new,
            total.updated,
            total.unchanged,
            total.deleted,
            total.parse_errors,
        )
        return total

    def _write_progress(
        self,
        conn,
        *,
        current_root: str,
        total: ScanStats,
        root_stats: ScanStats | None = None,
        current_path: str = "",
        phase: str = "indexing",
        status: str = "running",
        total_files: int = 0,
    ) -> None:
        scanned = total.files_scanned + (root_stats.files_scanned if root_stats else 0)
        new = total.new + (root_stats.new if root_stats else 0)
        updated = total.updated + (root_stats.updated if root_stats else 0)

        index_started = db.get_meta(conn, "indexer_index_started") or db.get_meta(
            conn, "indexer_started"
        )
        eta = ""
        rate_s = ""
        try:
            started_ts = float(index_started) if index_started else 0.0
        except ValueError:
            started_ts = 0.0
        elapsed = time.time() - started_ts if started_ts else 0.0
        if scanned >= 20 and elapsed >= 2.0:
            rate = scanned / elapsed
            rate_s = f"{rate:.3f}"
            if total_files > scanned:
                remaining = (total_files - scanned) / rate
                eta = str(int(remaining))
            else:
                eta = "0"
        if status == "idle":
            eta = "0"

        db.set_meta(conn, "indexer_current_root", current_root)
        db.set_meta(conn, "indexer_current_path", current_path[:500])
        db.set_meta(conn, "indexer_phase", phase)
        db.set_meta(conn, "indexer_files_scanned", str(scanned))
        if total_files > 0:
            db.set_meta(conn, "indexer_total_files", str(total_files))
        db.set_meta(conn, "indexer_new", str(new))
        db.set_meta(conn, "indexer_updated", str(updated))
        db.set_meta(conn, "indexer_status", status)
        db.set_meta(conn, "indexer_heartbeat", str(int(time.time())))
        db.set_meta(conn, "indexer_eta_seconds", eta)
        db.set_meta(conn, "indexer_rate", rate_s)
        db.set_meta(conn, "indexer_elapsed_seconds", str(int(elapsed)) if elapsed else "0")
        conn.commit()
        perf = get_active_perf()
        if perf is not None:
            perf.maybe_sample(
                stats={
                    "files_scanned": scanned,
                    "new": new,
                    "updated": updated,
                    "unchanged": total.unchanged
                    + (root_stats.unchanged if root_stats else 0),
                    "deleted": total.deleted
                    + (root_stats.deleted if root_stats else 0),
                    "parse_errors": total.parse_errors
                    + (root_stats.parse_errors if root_stats else 0),
                }
            )

    def _paths_to_skip(self) -> set[str]:
        paths = {
            normalize_path(self.db_path),
            normalize_path(str(self.db_path) + "-wal"),
            normalize_path(str(self.db_path) + "-shm"),
        }
        from app.core.config import get_app_data_dir, get_default_logs_dir, get_project_root

        paths.add(normalize_path(get_default_logs_dir()))
        paths.add(normalize_path(get_app_data_dir() / "logs"))
        # Slot downloads and updater work dirs must not re-enter the index.
        try:
            install = get_project_root()
            paths.add(normalize_path(install / ".updates"))
            for child in install.iterdir():
                name = child.name.lower()
                if child.is_dir() and (
                    name.startswith("update_") or name.startswith("work_")
                ):
                    paths.add(normalize_path(child))
        except OSError:
            pass
        return paths

    def _iter_root_files(
        self,
        root_path: str,
        skip_paths: set[str],
        *,
        metadata_backend: str,
        on_progress,
        walk_state: WalkState | None = None,
    ):
        """Yield ScannedFile from MFT (if requested/available) or scandir."""
        use_mft = metadata_backend == "mft"
        if use_mft:
            try:
                from app.indexer.ntfs_mft import (
                    is_ntfs_volume,
                    iter_mft_files,
                    mft_entries_to_scanned,
                )

                if is_ntfs_volume(root_path):
                    # Skip per-file os.stat during enum; indexer stats only on
                    # new/changed candidates (less SSD wear on huge volumes).
                    entries = iter_mft_files(
                        root_path,
                        excluded_directories=self.config.excluded_directories,
                        excluded_extensions=self.config.excluded_extensions,
                        excluded_patterns=self.config.excluded_patterns,
                        extra_paths_to_skip=skip_paths,
                        stat_sizes=False,
                    )
                    if entries is not None:
                        logger.info(
                            "Using MFT metadata backend for %s (%d files)",
                            root_path,
                            len(entries),
                        )
                        scanned_list = mft_entries_to_scanned(entries)
                        for i, scanned in enumerate(scanned_list):
                            if on_progress and i % 1000 == 0:
                                on_progress(scanned.filepath, 0, i)
                            yield scanned
                        return
                    logger.info(
                        "MFT unavailable for %s — falling back to scandir", root_path
                    )
                else:
                    logger.info("Root %s is not NTFS — scandir", root_path)
            except Exception:
                logger.exception("MFT enum failed for %s — scandir fallback", root_path)

        yield from iter_files(
            root_path,
            excluded_directories=self.config.excluded_directories,
            excluded_extensions=self.config.excluded_extensions,
            excluded_patterns=self.config.excluded_patterns,
            extra_paths_to_skip=skip_paths,
            on_progress=on_progress,
            walk_state=walk_state,
        )

    def _scan_root(
        self,
        conn,
        root_id: int,
        root_path: str,
        skip_paths: set[str],
        *,
        total_so_far: ScanStats | None = None,
        total_files: int = 0,
        metadata_backend: str = "scandir",
    ) -> ScanStats:
        stats = ScanStats()
        scan_id = db.next_scan_id(conn)
        now = int(time.time())
        db.update_scan_root_stats(conn, root_id, last_scan_started=now)
        self._write_progress(
            conn,
            current_root=root_path,
            total=total_so_far or ScanStats(),
            root_stats=stats,
            total_files=total_files,
        )

        logger.info(
            "Scanning root id=%s path=%s scan_id=%s workers=%s total_files=%s",
            root_id,
            root_path,
            scan_id,
            self.config.resolved_worker_threads(),
            total_files,
        )

        if not is_path_accessible(root_path):
            logger.error(
                "Scan root inaccessible — skipping deletion for safety: %s", root_path
            )
            db.update_scan_root_stats(
                conn,
                root_id,
                error_count=(db.get_scan_root(conn, root_id).error_count if db.get_scan_root(conn, root_id) else 0)
                + 1,
            )
            return stats

        progress_every = _COMMIT_EVERY
        pending_writes = 0
        seen_batch: list[int] = []
        max_bytes = self.config.max_content_bytes()
        last_progress_t = time.monotonic()
        base_total = total_so_far or ScanStats()
        walk_state = WalkState()
        workers = self.config.resolved_worker_threads()
        max_inflight = max(workers * 3, workers + 2)

        def _flush_seen_batch() -> None:
            nonlocal seen_batch
            if not seen_batch:
                return
            db.touch_files_seen_batch(conn, seen_batch, scan_id, root_id)
            seen_batch = []

        def _flush_progress(path: str, *, force: bool = False) -> None:
            nonlocal pending_writes, last_progress_t
            now = time.monotonic()
            interval_due = (now - last_progress_t) >= _PROGRESS_INTERVAL
            batch_due = pending_writes >= progress_every
            if pending_writes == 0 and not seen_batch:
                if not force and not interval_due:
                    return
            elif not force and not batch_due and not interval_due and len(seen_batch) < 500:
                return
            _flush_seen_batch()
            self._write_progress(
                conn,
                current_root=root_path,
                total=base_total,
                root_stats=stats,
                current_path=path,
                phase="indexing",
                total_files=total_files,
            )
            pending_writes = 0
            last_progress_t = now
            if stats.files_scanned and stats.files_scanned % 500 == 0:
                eta = db.get_meta(conn, "indexer_eta_seconds") or "?"
                logger.info(
                    "Progress root=%s scanned=%d/%d new=%d updated=%d unchanged=%d "
                    "eta~%ss workers=%d",
                    root_path,
                    stats.files_scanned + base_total.files_scanned,
                    total_files,
                    stats.new,
                    stats.updated,
                    stats.unchanged,
                    eta,
                    workers,
                )

        def _heartbeat(path: str, _dirs: int, files_seen: int) -> None:
            _flush_progress(path)
            if files_seen and files_seen % 1000 == 0:
                logger.info("Walking %s — seen ~%d files so far", root_path, files_seen)

        def _maybe_progress(path: str = "") -> None:
            nonlocal pending_writes
            pending_writes += 1
            _flush_progress(path)

        try:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="idx") as pool:
                inflight: dict[Future, _ParseJob] = {}

                def _drain(done_futures: set[Future]) -> None:
                    for fut in done_futures:
                        job = inflight.pop(fut)
                        try:
                            content, status_val, err = fut.result()
                        except Exception as exc:  # noqa: BLE001
                            logger.exception("Worker failed for %s", job.scanned.filepath)
                            content, status_val, err = (
                                "",
                                ContentIndexStatus.ERROR.value,
                                str(exc)[:500],
                            )
                        self._apply_parsed(
                            conn,
                            job,
                            content=content,
                            status=ContentIndexStatus(status_val),
                            err=err,
                            stats=stats,
                        )
                        _maybe_progress(job.scanned.filepath)

                def _wait_slot() -> None:
                    while len(inflight) >= max_inflight:
                        finished, _ = wait(
                            set(inflight.keys()), return_when=FIRST_COMPLETED
                        )
                        _drain(finished)

                for scanned in self._iter_root_files(
                    root_path,
                    skip_paths,
                    metadata_backend=metadata_backend,
                    on_progress=_heartbeat,
                    walk_state=walk_state,
                ):
                    stats.files_scanned += 1
                    try:
                        identity = db.get_file_identity_by_path(conn, scanned.filepath)
                        # MFT without per-file stat: size may be 0. Trust mtime match.
                        if identity is not None:
                            file_id, old_mtime, old_size = identity
                            mtime_match = old_mtime == scanned.modified_time
                            size_match = (
                                scanned.file_size == 0
                                or old_size == scanned.file_size
                            )
                            if mtime_match and size_match:
                                seen_batch.append(file_id)
                                if len(seen_batch) >= 500:
                                    _flush_seen_batch()
                                stats.unchanged += 1
                                perf_s = get_active_perf()
                                if perf_s is not None:
                                    perf_s.note_metadata_only()
                                _maybe_progress(scanned.filepath)
                                continue

                        # Need accurate size/mtime before parse/insert (MFT lazy path)
                        if scanned.file_size == 0 and metadata_backend == "mft":
                            try:
                                st = os.stat(scanned.filepath)
                                scanned = replace(
                                    scanned,
                                    file_size=int(st.st_size),
                                    modified_time=int(st.st_mtime),
                                )
                            except OSError:
                                pass
                            if identity is not None:
                                file_id, old_mtime, old_size = identity
                                if (
                                    old_mtime == scanned.modified_time
                                    and old_size == scanned.file_size
                                ):
                                    seen_batch.append(file_id)
                                    if len(seen_batch) >= 500:
                                        _flush_seen_batch()
                                    stats.unchanged += 1
                                    perf_s = get_active_perf()
                                    if perf_s is not None:
                                        perf_s.note_metadata_only()
                                    _maybe_progress(scanned.filepath)
                                    continue

                        existing = db.get_file_by_path(conn, scanned.filepath)
                        doc_type = document_type_for_extension(scanned.extension).value

                        needs_parse = (
                            scanned.extension in CONTENT_EXTENSIONS
                            and get_parser(scanned.extension) is not None
                            and scanned.file_size <= max_bytes
                        )
                        job = _ParseJob(
                            scanned=scanned,
                            existing=existing,
                            doc_type=doc_type,
                            root_id=root_id,
                            scan_id=scan_id,
                        )
                        if needs_parse:
                            perf_s = get_active_perf()
                            if perf_s is not None:
                                perf_s.note_content_read(scanned.file_size)
                        if needs_parse and workers > 1:
                            _wait_slot()
                            fut = pool.submit(
                                extract_content_job,
                                scanned.filepath,
                                scanned.extension,
                                scanned.file_size,
                                max_bytes,
                            )
                            inflight[fut] = job
                        else:
                            # Serial path: tiny/skipped formats or workers==1
                            content, status_val, err = extract_content_job(
                                scanned.filepath,
                                scanned.extension,
                                scanned.file_size,
                                max_bytes,
                            )
                            self._apply_parsed(
                                conn,
                                job,
                                content=content,
                                status=ContentIndexStatus(status_val),
                                err=err,
                                stats=stats,
                            )
                            _maybe_progress(scanned.filepath)
                    except (PermissionError, FileNotFoundError, OSError) as exc:
                        stats.permission_errors += 1
                        logger.debug("File error %s: %s", scanned.filepath, exc)
                    except Exception:
                        stats.parse_errors += 1
                        logger.exception("Unexpected error for %s", scanned.filepath)

                # Drain remaining parse jobs
                while inflight:
                    finished, _ = wait(set(inflight.keys()), return_when=FIRST_COMPLETED)
                    _drain(finished)

            _flush_seen_batch()
            _flush_progress("", force=True)

            # Only delete missing after a complete walk. Skipped directories keep their rows.
            if walk_state.incomplete:
                logger.warning(
                    "Incomplete walk for %s (%d dirs skipped) — keeping previous rows",
                    root_path,
                    len(walk_state.skipped_dirs),
                )
                db.set_meta(conn, f"root_{root_id}_rescan", "1")
                stats.deleted = 0
            else:
                deleted = db.delete_missing_for_root(conn, root_id, scan_id)
                stats.deleted = deleted
                db.set_meta(conn, f"root_{root_id}_rescan", "")
            conn.commit()

            db.update_scan_root_stats(
                conn,
                root_id,
                last_scan_completed=int(time.time()),
                last_scan_id=scan_id,
                file_count=stats.files_scanned,
                error_count=stats.parse_errors + stats.permission_errors,
            )
            conn.commit()
            logger.info(
                "Root done %s: scanned=%d new=%d updated=%d unchanged=%d deleted=%d",
                root_path,
                stats.files_scanned,
                stats.new,
                stats.updated,
                stats.unchanged,
                stats.deleted,
            )
        except Exception:
            logger.exception(
                "Scan aborted for %s — NOT deleting missing files", root_path
            )
            conn.rollback()
            # Mark error but do not purge
            try:
                existing = db.get_scan_root(conn, root_id)
                db.update_scan_root_stats(
                    conn,
                    root_id,
                    error_count=(existing.error_count if existing else 0) + 1,
                )
                db.set_meta(conn, "indexer_status", "error")
                db.set_meta(
                    conn,
                    "indexer_last_error",
                    f"Збій під час сканування: {root_path}",
                )
                conn.commit()
            except Exception:
                logger.exception("Failed to update root error_count")
        return stats

    def _apply_parsed(
        self,
        conn,
        job: _ParseJob,
        *,
        content: str,
        status: ContentIndexStatus,
        err: str | None,
        stats: ScanStats,
    ) -> None:
        if status == ContentIndexStatus.ERROR:
            stats.parse_errors += 1
        scanned = job.scanned
        now = int(time.time())
        if job.existing is not None:
            existing = job.existing
            existing.filename = scanned.filename
            existing.parent_path = scanned.parent_path
            existing.extension = scanned.extension
            existing.document_type = job.doc_type
            existing.modified_time = scanned.modified_time
            existing.file_size = scanned.file_size
            existing.content = content
            existing.content_indexed = int(status.value)
            existing.index_error = err
            existing.scan_root_id = job.root_id
            existing.last_seen_scan = job.scan_id
            existing.indexed_at = now
            db.update_file(conn, existing)
            stats.updated += 1
            return

        record = FileRecord(
            id=None,
            filename=scanned.filename,
            filepath=scanned.filepath,
            parent_path=scanned.parent_path,
            extension=scanned.extension,
            document_type=job.doc_type,
            modified_time=scanned.modified_time,
            file_size=scanned.file_size,
            content=content,
            content_indexed=int(status.value),
            index_error=err,
            scan_root_id=job.root_id,
            last_seen_scan=job.scan_id,
            indexed_at=now,
        )
        db.insert_file(conn, record)
        stats.new += 1

    def index_files(self, filepaths: list[str | Path]) -> ScanStats:
        """Targeted update for specific changed/deleted files (from watcher or CLI)."""
        return self._index_files_locked(filepaths)

    def _index_files_locked(self, filepaths: list[str | Path]) -> ScanStats:
        stats = ScanStats()
        targets = self._expand_index_targets(filepaths)
        with db.db_connection(self.db_path) as conn:
            roots = db.list_scan_roots(conn, enabled_only=True)
            if not roots:
                return stats

            skip_paths = self._paths_to_skip()
            max_bytes = self.config.max_content_bytes()
            now = int(time.time())
            touched_root_ids: set[int] = set()
            content_delta = 0
            indexed_status_val = int(ContentIndexStatus.INDEXED.value)

            for norm in targets:
                matching_root = self._root_for_path(roots, norm)
                if matching_root is None or matching_root.id is None:
                    continue
                if _same_path(norm, matching_root.path):
                    raise RuntimeError(
                        f"scan root change needs a full scan: {matching_root.path}"
                    )

                path_obj = Path(norm)
                long_norm = to_long_path(norm)
                exists = os.path.exists(long_norm)
                is_file = exists and os.path.isfile(long_norm)
                if not exists or not is_file:
                    if not exists:
                        del_count, del_content = self._delete_indexed_path(
                            conn, norm, matching_root.id
                        )
                        stats.deleted += del_count
                        if del_count > 0:
                            touched_root_ids.add(matching_root.id)
                            content_delta -= del_content
                    stats.files_scanned += 1
                    continue

                filename = path_obj.name
                ext = path_obj.suffix.lower()
                if should_exclude_file(
                    filename,
                    ext,
                    excluded_extensions=self.config.excluded_extensions,
                    excluded_patterns=self.config.excluded_patterns,
                    extra_paths_to_skip=skip_paths,
                    filepath=norm,
                ):
                    continue
                if self._parent_excluded(path_obj, matching_root.path):
                    continue

                stats.files_scanned += 1
                try:
                    mtime, size = get_file_mtime_size(path_obj)
                    existing = db.find_file_by_path(conn, norm)
                    doc_type = document_type_for_extension(ext).value

                    if (
                        existing is not None
                        and existing.modified_time == mtime
                        and existing.file_size == size
                    ):
                        stats.unchanged += 1
                        continue

                    content, status_val, err = extract_content_job(
                        norm, ext, size, max_bytes
                    )
                    status = ContentIndexStatus(status_val)
                    if status == ContentIndexStatus.ERROR:
                        stats.parse_errors += 1

                    if existing is not None:
                        was_indexed = (
                            1 if existing.content_indexed == indexed_status_val else 0
                        )
                        now_indexed = 1 if status == ContentIndexStatus.INDEXED else 0
                        content_delta += now_indexed - was_indexed
                        touched_root_ids.add(matching_root.id)
                        existing.filename = filename
                        existing.parent_path = str(path_obj.parent)
                        existing.extension = ext
                        existing.document_type = doc_type
                        existing.modified_time = mtime
                        existing.file_size = size
                        existing.content = content
                        existing.content_indexed = int(status.value)
                        existing.index_error = err
                        existing.scan_root_id = matching_root.id
                        existing.indexed_at = now
                        db.update_file(conn, existing)
                        stats.updated += 1
                    else:
                        if status == ContentIndexStatus.INDEXED:
                            content_delta += 1
                        touched_root_ids.add(matching_root.id)
                        rec = FileRecord(
                            id=None,
                            filename=filename,
                            filepath=norm,
                            parent_path=str(path_obj.parent),
                            extension=ext,
                            document_type=doc_type,
                            modified_time=mtime,
                            file_size=size,
                            content=content,
                            content_indexed=int(status.value),
                            index_error=err,
                            scan_root_id=matching_root.id,
                            last_seen_scan=matching_root.last_scan_id or 0,
                            indexed_at=now,
                        )
                        db.insert_file(conn, rec)
                        stats.new += 1
                except Exception as exc:
                    stats.parse_errors += 1
                    logger.debug("Error indexing file %s: %s", norm, exc)

            if content_delta != 0:
                cached = db.get_meta(conn, "stats_content_indexed_count")
                if cached is not None and cached.isdigit():
                    db.set_meta(
                        conn,
                        "stats_content_indexed_count",
                        str(max(0, int(cached) + content_delta)),
                    )
                else:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM files WHERE content_indexed = 1"
                    ).fetchone()
                    db.set_meta(
                        conn,
                        "stats_content_indexed_count",
                        str(int(row[0]) if row else 0),
                    )

            db.set_meta(conn, "last_successful_scan", str(int(time.time())))
            for root in roots:
                if root.id is None or root.id not in touched_root_ids:
                    continue
                cnt_row = conn.execute(
                    "SELECT COUNT(*) FROM files WHERE scan_root_id = ?", (root.id,)
                ).fetchone()
                if cnt_row:
                    db.update_scan_root_stats(conn, root.id, file_count=int(cnt_row[0]))
            conn.commit()
            db.wal_checkpoint(conn, "PASSIVE")
        return stats

    def _expand_index_targets(self, filepaths: list[str | Path]) -> list[str]:
        """Turn watcher paths into files. A large directory falls back to a full scan."""
        out: list[str] = []
        seen: set[str] = set()
        for raw in filepaths:
            norm = normalize_path(raw)
            long_norm = to_long_path(norm)
            if os.path.isdir(long_norm):
                added = 0
                stack = [long_norm]
                while stack:
                    cur = stack.pop()
                    try:
                        with os.scandir(cur) as it:
                            for entry in it:
                                try:
                                    if entry.is_dir(follow_symlinks=False):
                                        stack.append(entry.path)
                                        continue
                                    is_file = entry.is_file(follow_symlinks=False)
                                except OSError:
                                    continue
                                if not is_file:
                                    continue
                                added += 1
                                if added > 200:
                                    raise RuntimeError(
                                        f"directory change is too large for a targeted update: {norm}"
                                    )
                                display = from_long_path(entry.path)
                                key = os.path.normcase(display)
                                if key not in seen:
                                    seen.add(key)
                                    out.append(display)
                    except OSError:
                        continue
                continue
            key = os.path.normcase(norm)
            if key not in seen:
                seen.add(key)
                out.append(norm)
        return out

    def _root_for_path(self, roots: list, norm: str):
        """Prefer the deepest matching scan root when folders are nested."""
        best = None
        best_len = -1
        for root in roots:
            if not _path_under_root(norm, root.path):
                continue
            length = len(os.path.normcase(os.path.normpath(root.path)).rstrip("\\/"))
            if length > best_len:
                best = root
                best_len = length
        return best

    def _parent_excluded(self, path_obj: Path, root_path: str) -> bool:
        root_n = os.path.normcase(os.path.normpath(root_path))
        for parent in path_obj.parents:
            if os.path.normcase(os.path.normpath(parent)) == root_n:
                break
            if should_exclude_dir(parent.name, self.config.excluded_directories):
                return True
        return False

    def _delete_indexed_path(self, conn, norm: str, root_id: int) -> tuple[int, int]:
        deleted = 0
        deleted_content = 0
        indexed_val = int(ContentIndexStatus.INDEXED.value)
        existing = db.find_file_by_path(conn, norm)
        if existing is not None and existing.id is not None:
            if existing.content_indexed == indexed_val:
                deleted_content += 1
            conn.execute("DELETE FROM files WHERE id = ?", (existing.id,))
            deleted += 1
        prefix = os.path.normpath(norm).rstrip("\\/") + os.sep
        like = (
            prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        )
        cnt_row = conn.execute(
            "SELECT COUNT(*) FROM files WHERE scan_root_id = ? "
            "AND content_indexed = 1 AND filepath LIKE ? ESCAPE '\\'",
            (root_id, like),
        ).fetchone()
        prefix_content = int(cnt_row[0]) if cnt_row else 0
        cur = conn.execute(
            "DELETE FROM files WHERE scan_root_id = ? AND filepath LIKE ? ESCAPE '\\'",
            (root_id, like),
        )
        deleted += cur.rowcount
        if cur.rowcount == 0:
            cnt_row_ci = conn.execute(
                "SELECT COUNT(*) FROM files WHERE scan_root_id = ? "
                "AND content_indexed = 1 AND lower(filepath) LIKE lower(?) ESCAPE '\\'",
                (root_id, like),
            ).fetchone()
            prefix_content = int(cnt_row_ci[0]) if cnt_row_ci else 0
            cur = conn.execute(
                "DELETE FROM files WHERE scan_root_id = ? "
                "AND lower(filepath) LIKE lower(?) ESCAPE '\\'",
                (root_id, like),
            )
            deleted += cur.rowcount
        deleted_content += prefix_content
        return deleted, deleted_content

    def _extract_content(
        self,
        filepath: str,
        extension: str,
        file_size: int,
        max_bytes: int,
    ) -> tuple[str, ContentIndexStatus, str | None]:
        content, status_val, err = extract_content_job(
            filepath, extension, file_size, max_bytes
        )
        return content, ContentIndexStatus(status_val), err


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LocalSearch Indexer")
    parser.add_argument("--scan", action="store_true", help="Run incremental scan")
    parser.add_argument("--rebuild", action="store_true", help="Clear and full rebuild")
    parser.add_argument("--root", type=int, default=None, help="Scan only this root id")
    parser.add_argument(
        "--files",
        nargs="+",
        default=None,
        help="Targeted update for specific file paths",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Parser worker threads (default: from config / auto)",
    )
    parser.add_argument(
        "--metadata-backend",
        choices=("auto", "mft", "scandir"),
        default=None,
        help="File listing backend (mft needs admin + NTFS)",
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    setup_logging("localsearch.indexer", logfile="indexer.log", verbose=args.verbose)
    logging.getLogger("app").setLevel(logging.DEBUG if args.verbose else logging.INFO)
    set_process_below_normal_priority()

    if not args.scan and not args.rebuild and not args.files:
        args.scan = True

    lock = IndexerLock()
    try:
        lock.acquire()
    except IndexerLockError as exc:
        logger.error("%s", exc)
        print(str(exc), file=sys.stderr)
        return 2

    try:
        cfg = load_config()
        if args.workers is not None:
            cfg.worker_threads = max(1, args.workers)
        indexer = Indexer(cfg)
        logger.info("Using %d worker threads", cfg.resolved_worker_threads())
        if args.files:
            logger.info("Running targeted index for %d files", len(args.files))
            stats = indexer.index_files(args.files)
        else:
            stats = indexer.run(
                rebuild=args.rebuild,
                root_id=args.root,
                metadata_backend=args.metadata_backend,
            )
        print(
            f"Done: scanned={stats.files_scanned} new={stats.new} "
            f"updated={stats.updated} unchanged={stats.unchanged} "
            f"deleted={stats.deleted} errors={stats.parse_errors} "
            f"workers={cfg.resolved_worker_threads()}"
        )
        return 0
    except Exception as exc:
        logger.exception("Indexer failed")
        try:
            cfg = load_config()
            with db.db_connection(cfg.resolved_database_path()) as conn:
                db.set_meta(conn, "indexer_status", "error")
                db.set_meta(conn, "indexer_last_error", str(exc)[:500])
                db.set_meta(conn, "indexer_pid", "")
                db.set_meta(conn, "indexer_phase", "error")
        except Exception:
            logger.exception("Failed to persist indexer error status")
        return 1
    finally:
        # Always clear "running" if we still hold meta as running (crash/kill safety)
        try:
            cfg = load_config()
            with db.db_connection(cfg.resolved_database_path()) as conn:
                if (db.get_meta(conn, "indexer_status") or "") == "running":
                    db.set_meta(conn, "indexer_status", "idle")
                    db.set_meta(conn, "indexer_pid", "")
                    db.set_meta(conn, "indexer_phase", "idle")
        except Exception:
            logger.debug("Indexer status cleanup failed", exc_info=True)
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
