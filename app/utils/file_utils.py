"""File-system helpers for Windows paths and exclusions."""

from __future__ import annotations

import fnmatch
import os
import stat
from pathlib import Path


def normalize_path(path: str | Path) -> str:
    return str(Path(path))


def to_long_path(path: str | Path) -> str:
    """Prefix with \\\\?\\ for Windows paths longer than ~260 chars."""
    p = str(Path(path))
    if os.name != "nt":
        return p
    if p.startswith("\\\\?\\") or p.startswith("\\\\.\\"):
        return p
    if p.startswith("\\\\"):
        # UNC: \\server\share -> \\?\UNC\server\share
        return "\\\\?\\UNC\\" + p[2:]
    if len(p) >= 240:
        return "\\\\?\\" + p
    return p


def from_long_path(path: str) -> str:
    if path.startswith("\\\\?\\UNC\\"):
        return "\\" + path[7:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path


def get_file_mtime_size(path: str | Path) -> tuple[int, int]:
    """Return (mtime_ns//1e9 as int seconds, size). Uses os.stat once."""
    st = os.stat(to_long_path(path))
    mtime = int(st.st_mtime)
    size = int(st.st_size)
    return mtime, size


def is_reparse_point(entry: os.DirEntry) -> bool:
    """Detect Windows symlink / junction / reparse points."""
    try:
        st = entry.stat(follow_symlinks=False)
        return bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return False
    except AttributeError:
        # Non-Windows or missing attribute
        try:
            return entry.is_symlink()
        except OSError:
            return False


def should_exclude_dir(name: str, excluded_directories: list[str]) -> bool:
    lower = name.lower()
    for item in excluded_directories:
        if lower == item.lower():
            return True
    return False


def should_exclude_file(
    filename: str,
    extension: str,
    *,
    excluded_extensions: list[str],
    excluded_patterns: list[str],
    extra_paths_to_skip: set[str] | None = None,
    filepath: str = "",
) -> bool:
    if filename.startswith("~$"):
        return True
    ext = extension.lower() if extension.startswith(".") else f".{extension.lower()}"
    for e in excluded_extensions:
        ee = e.lower() if e.startswith(".") else f".{e.lower()}"
        if ext == ee:
            return True
    for pattern in excluded_patterns:
        if fnmatch.fnmatch(filename, pattern) or fnmatch.fnmatch(filename.lower(), pattern.lower()):
            return True
    if extra_paths_to_skip and filepath:
        norm = normalize_path(filepath).lower()
        for skip in extra_paths_to_skip:
            if norm == skip.lower() or norm.startswith(skip.lower() + os.sep):
                return True
            # Also skip db sidecars
            base = skip.lower()
            if norm in {base + "-wal", base + "-shm", base + "-journal"}:
                return True
    return False


def split_filename(path: str | Path) -> tuple[str, str, str]:
    """Return (filename, parent_path, extension_with_dot)."""
    p = Path(path)
    return p.name, str(p.parent), p.suffix.lower()


def is_path_accessible(path: str | Path) -> bool:
    try:
        p = Path(path)
        if not p.exists():
            return False
        # Try listing or stating
        if p.is_dir():
            next(os.scandir(to_long_path(p)), None)
        else:
            p.stat()
        return True
    except OSError:
        return False


def format_size(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{num_bytes} B"


def format_timestamp(ts: int | None) -> str:
    if not ts:
        return "—"
    import datetime as dt

    return dt.datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M")
