"""Filesystem watcher with debounce for scan-root changes."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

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
    ) -> None:
        self._roots = [str(Path(r)) for r in roots if r]
        self._debounce = max(5.0, float(debounce_seconds))
        self._on_change = on_change
        self._lock = threading.Lock()
        self._changed_paths: set[str] = set()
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
                if src:
                    watcher._record_path(src)
                dest = getattr(event, "dest_path", None)
                if dest:
                    watcher._record_path(dest)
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

    def _record_path(self, path: str) -> None:
        if self._stopped:
            return
        with self._lock:
            self._changed_paths.add(str(Path(path)))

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
