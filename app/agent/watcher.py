"""Filesystem watcher with debounce for scan-root changes."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from app.utils.file_utils import should_exclude_dir, should_exclude_file

logger = logging.getLogger(__name__)


class DebouncedRootWatcher:
    """
    Watch directories; after quiet period call on_change().

    Uses watchdog if available; otherwise no-op (timer-only agent still works).
    """

    def __init__(
        self,
        roots: list[str],
        *,
        debounce_seconds: float = 45.0,
        on_change: Callable[..., None] | None = None,
        max_paths: int = 500,
        excluded_directories: list[str] | None = None,
        excluded_extensions: list[str] | None = None,
        excluded_patterns: list[str] | None = None,
    ) -> None:
        self._roots = [str(Path(r)) for r in roots if r]
        self._debounce = max(5.0, float(debounce_seconds))
        self._on_change = on_change
        self._max_paths = max(1, int(max_paths))
        self._excluded_directories = list(excluded_directories or [])
        self._excluded_extensions = list(excluded_extensions or [])
        self._excluded_patterns = list(excluded_patterns or [])
        self._lock = threading.Lock()
        self._changed_paths: set[str] = set()
        self._overflow = False
        self._pending = False
        self._last_event = 0.0
        self._observer = None
        self._timer: threading.Timer | None = None
        self._stopped = False

    def start(self) -> bool:
        if not self._roots:
            return False
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError:
            logger.warning("watchdog not installed — FS watcher disabled")
            return False

        watcher = self

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event) -> None:  # noqa: N802
                # Ignore directory-only open noise somewhat
                if getattr(event, "is_directory", False) and event.event_type in (
                    "opened",
                    "closed",
                ):
                    return
                src = getattr(event, "src_path", None)
                recorded = False
                if src:
                    recorded = watcher._record_path(src) or recorded
                dest = getattr(event, "dest_path", None)
                if dest:
                    recorded = watcher._record_path(dest) or recorded
                if recorded:
                    watcher._signal()

        observer = Observer()
        handler = Handler()
        started_any = False
        for root in self._roots:
            path = Path(root)
            if not path.exists() or not path.is_dir():
                logger.warning("Watcher skip missing root: %s", root)
                continue
            try:
                observer.schedule(handler, str(path), recursive=True)
                started_any = True
            except Exception:
                logger.exception("Cannot watch %s", root)
        if not started_any:
            return False
        observer.daemon = True
        observer.start()
        self._observer = observer
        logger.info(
            "FS watcher started on %d roots (debounce=%.0fs)",
            len(self._roots),
            self._debounce,
        )
        return True

    def _is_excluded(self, raw_path: str) -> bool:
        path = Path(raw_path)
        if self._excluded_directories:
            rel_parts: tuple[str, ...] | None = None
            norm_path = os.path.normcase(os.path.normpath(str(path)))
            for root in self._roots:
                norm_root = os.path.normcase(os.path.normpath(root))
                prefix = norm_root.rstrip("\\/") + os.sep
                if norm_path == norm_root:
                    rel_parts = ()
                    break
                if norm_path.startswith(prefix):
                    rel = os.path.normpath(str(path))[len(prefix) :]
                    rel_parts = Path(rel).parts
                    break
            parts_to_check = rel_parts if rel_parts is not None else path.parts
            for part in parts_to_check:
                if should_exclude_dir(part, self._excluded_directories):
                    return True
        if self._excluded_extensions or self._excluded_patterns:
            if should_exclude_file(
                path.name,
                path.suffix.lower(),
                excluded_extensions=self._excluded_extensions,
                excluded_patterns=self._excluded_patterns,
            ):
                return True
        return False

    def _record_path(self, path: str) -> bool:
        if self._stopped or self._is_excluded(path):
            return False
        norm = str(Path(path))
        with self._lock:
            if self._overflow:
                return True
            if len(self._changed_paths) >= self._max_paths:
                self._overflow = True
                self._changed_paths.clear()
                return True
            self._changed_paths.add(norm)
            return True

    def _signal(self) -> None:
        if self._stopped:
            return
        with self._lock:
            self._pending = True
            self._last_event = time.monotonic()
            # One timer per burst: later events only refresh the quiet deadline.
            if self._timer is None:
                self._timer = threading.Timer(self._debounce, self._fire)
                self._timer.daemon = True
                self._timer.start()

    def _fire(self) -> None:
        with self._lock:
            self._timer = None
            if not self._pending:
                return
            # Quiet period from the latest event; otherwise wait once more.
            waited = time.monotonic() - self._last_event
            if waited < self._debounce - 0.5:
                remaining = max(0.05, self._debounce - waited)
                self._timer = threading.Timer(remaining, self._fire)
                self._timer.daemon = True
                self._timer.start()
                return
            self._pending = False
            if self._overflow:
                self._overflow = False
                self._changed_paths.clear()
                paths: set[str] | None = None
            else:
                paths = set(self._changed_paths)
                self._changed_paths.clear()

        if self._on_change and not self._stopped:
            try:
                import inspect

                sig = inspect.signature(self._on_change)
                if len(sig.parameters) >= 1:
                    self._on_change(paths)
                else:
                    self._on_change()
            except Exception:
                logger.exception("Watcher on_change failed")

    def stop(self) -> None:
        self._stopped = True
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=5)
            except Exception:
                pass
            self._observer = None
