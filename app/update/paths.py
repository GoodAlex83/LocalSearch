"""Safe Windows-relative path validation for update install/extract/cleanup."""

from __future__ import annotations

import os
import re
from pathlib import Path, PureWindowsPath

_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_ADS_RE = re.compile(r":")
_BAD_CHARS = re.compile(r'[<>"|?*\x00-\x1f]')


class UnsafePathError(ValueError):
    """Raised when a relative path is unsafe for install-dir writes."""


def normalize_rel_path(raw: str) -> str:
    """Return a normalized relative POSIX-style path (forward slashes)."""
    if raw is None:
        raise UnsafePathError("empty path")
    text = str(raw).replace("\\", "/").strip()
    if not text or text in (".", "./"):
        raise UnsafePathError("empty path")
    if text.startswith("/") or text.startswith("\\"):
        raise UnsafePathError(f"absolute path: {raw!r}")
    # Drive / UNC
    p = PureWindowsPath(text.replace("/", "\\"))
    if p.is_absolute() or p.drive or str(p).startswith("\\\\"):
        raise UnsafePathError(f"absolute/UNC path: {raw!r}")
    if text.startswith("//") or text.startswith("\\\\"):
        raise UnsafePathError(f"UNC path: {raw!r}")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts:
        raise UnsafePathError("empty path")
    if any(part == ".." for part in parts):
        raise UnsafePathError(f"parent traversal: {raw!r}")
    for part in parts:
        if _ADS_RE.search(part):
            raise UnsafePathError(f"ADS / colon in component: {raw!r}")
        if _BAD_CHARS.search(part):
            raise UnsafePathError(f"illegal characters: {raw!r}")
        stem = part.split(".")[0].upper()
        if stem in _RESERVED:
            raise UnsafePathError(f"reserved device name: {raw!r}")
        if part.endswith(" ") or part.endswith("."):
            raise UnsafePathError(f"trailing space/dot: {raw!r}")
    return "/".join(parts)


def resolve_under(root: Path | str, rel: str) -> Path:
    """Resolve rel under root; raise if the result escapes root."""
    root_path = Path(root).resolve()
    norm = normalize_rel_path(rel)
    candidate = (root_path / Path(*norm.split("/"))).resolve()
    try:
        candidate.relative_to(root_path)
    except ValueError as exc:
        raise UnsafePathError(f"escapes root: {rel!r}") from exc
    return candidate


def assert_no_reparse_points(path: Path) -> None:
    """Reject symlink / junction components that already exist on disk."""
    current = Path(path)
    parts: list[Path] = []
    while True:
        parts.append(current)
        if current.parent == current:
            break
        current = current.parent
    for item in reversed(parts):
        if not item.exists():
            continue
        if item.is_symlink():
            raise UnsafePathError(f"symlink in path: {item}")
        try:
            if bool(item.stat().st_file_attributes & 0x400):  # type: ignore[attr-defined]
                # FILE_ATTRIBUTE_REPARSE_POINT — not available on all Pythons
                raise UnsafePathError(f"reparse point: {item}")
        except AttributeError:
            # Fallback via GetFileAttributesW
            if os.name == "nt":
                import ctypes

                GetFileAttributesW = ctypes.windll.kernel32.GetFileAttributesW
                GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
                GetFileAttributesW.restype = ctypes.c_uint32
                attrs = GetFileAttributesW(str(item))
                if attrs != 0xFFFFFFFF and (attrs & 0x400):
                    raise UnsafePathError(f"reparse point: {item}")


def ensure_unique_casefold(paths: list[str]) -> None:
    """Reject duplicate relative paths that collide on case-insensitive FS."""
    seen: dict[str, str] = {}
    for raw in paths:
        norm = normalize_rel_path(raw)
        key = norm.casefold()
        if key in seen and seen[key] != norm:
            raise UnsafePathError(f"case collision: {seen[key]!r} vs {norm!r}")
        if key in seen:
            raise UnsafePathError(f"duplicate path: {norm!r}")
        seen[key] = norm
