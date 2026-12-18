"""Filesystem scanner using os.scandir with safe symlink handling."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from app.utils.file_utils import (
    is_reparse_point,
    should_exclude_dir,
    should_exclude_file,
    to_long_path,
)

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str, int, int], None]  # current_path, dirs_seen, files_seen


@dataclass(frozen=True)
class ScannedFile:
    filepath: str
    filename: str
    parent_path: str
    extension: str
    modified_time: int
    file_size: int


@dataclass
class WalkState:
    """Filled while walking. incomplete means some directories were skipped."""

    incomplete: bool = False
    skipped_dirs: list[str] = field(default_factory=list)


def _display_path(full: str) -> str:
    if full.startswith("\\\\?\\UNC\\"):
        return "\\" + full[7:]
    if full.startswith("\\\\?\\"):
        return full[4:]
    return full


def iter_files(
    root: str | Path,
    *,
    excluded_directories: list[str],
    excluded_extensions: list[str],
    excluded_patterns: list[str],
    extra_paths_to_skip: set[str] | None = None,
    on_progress: ProgressCallback | None = None,
    walk_state: WalkState | None = None,
) -> Iterator[ScannedFile]:
    """
    Recursively yield files under root.

    Does not follow directory reparse points / symlinks (cycle-safe default).
    Unreadable directories mark walk_state.incomplete so callers skip purge.
    """
    root_path = Path(root)
    start = to_long_path(root_path)
    stack = [start]
    skip = extra_paths_to_skip or set()
    dirs_seen = 0
    files_seen = 0
    last_progress = 0.0

    while stack:
        current = stack.pop()
        dirs_seen += 1
        now = time.monotonic()
        if on_progress and (now - last_progress) >= 1.0:
            on_progress(_display_path(current), dirs_seen, files_seen)
            last_progress = now

        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        name = entry.name
                        if entry.is_dir(follow_symlinks=False):
                            if should_exclude_dir(name, excluded_directories):
                                continue
                            if is_reparse_point(entry):
                                logger.debug("Skip reparse dir: %s", entry.path)
                                continue
                            stack.append(entry.path)
                            continue

                        if not entry.is_file(follow_symlinks=False):
                            continue

                        display = _display_path(entry.path)
                        ext = Path(name).suffix.lower()
                        if should_exclude_file(
                            name,
                            ext,
                            excluded_extensions=excluded_extensions,
                            excluded_patterns=excluded_patterns,
                            extra_paths_to_skip=skip,
                            filepath=display,
                        ):
                            continue

                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError as exc:
                            logger.debug("stat failed %s: %s", display, exc)
                            continue

                        files_seen += 1
                        yield ScannedFile(
                            filepath=display,
                            filename=name,
                            parent_path=str(Path(display).parent),
                            extension=ext,
                            modified_time=int(st.st_mtime),
                            file_size=int(st.st_size),
                        )
                    except (PermissionError, FileNotFoundError, OSError) as exc:
                        logger.debug("Skip entry error: %s", exc)
                        continue
        except (PermissionError, FileNotFoundError, OSError) as exc:
            logger.warning("Cannot scan directory %s: %s", current, exc)
            if walk_state is not None:
                walk_state.incomplete = True
                walk_state.skipped_dirs.append(_display_path(current))
            continue


def count_files(
    root: str | Path,
    *,
    excluded_directories: list[str],
    excluded_extensions: list[str],
    excluded_patterns: list[str],
    extra_paths_to_skip: set[str] | None = None,
    on_progress: ProgressCallback | None = None,
) -> int:
    """
    Fast file count (metadata only, no content open).

    Used to estimate indexing duration before the heavy pass.
    """
    root_path = Path(root)
    start = to_long_path(root_path)
    stack = [start]
    skip = extra_paths_to_skip or set()
    dirs_seen = 0
    files_seen = 0
    last_progress = 0.0

    while stack:
        current = stack.pop()
        dirs_seen += 1
        now = time.monotonic()
        if on_progress and (now - last_progress) >= 0.8:
            on_progress(_display_path(current), dirs_seen, files_seen)
            last_progress = now

        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        name = entry.name
                        if entry.is_dir(follow_symlinks=False):
                            if should_exclude_dir(name, excluded_directories):
                                continue
                            if is_reparse_point(entry):
                                continue
                            stack.append(entry.path)
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        display = _display_path(entry.path)
                        ext = Path(name).suffix.lower()
                        if should_exclude_file(
                            name,
                            ext,
                            excluded_extensions=excluded_extensions,
                            excluded_patterns=excluded_patterns,
                            extra_paths_to_skip=skip,
                            filepath=display,
                        ):
                            continue
                        files_seen += 1
                    except (PermissionError, FileNotFoundError, OSError):
                        continue
        except (PermissionError, FileNotFoundError, OSError) as exc:
            logger.warning("Cannot count directory %s: %s", current, exc)
            continue

    if on_progress:
        on_progress(_display_path(start), dirs_seen, files_seen)
    return files_seen
