"""Zip extraction that never writes outside a destination root."""

from __future__ import annotations

import zipfile
from pathlib import Path

from app.update.paths import UnsafePathError, assert_no_reparse_points, normalize_rel_path, resolve_under


def iter_safe_members(zf: zipfile.ZipFile):
    """Yield (ZipInfo, normalized relative path) for regular file members only."""
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        if not name or name.endswith("/"):
            continue
        # Reject symlink / absolute via external attributes (Unix) and path rules
        is_symlink = (info.external_attr >> 16) & 0o170000 == 0o120000
        if is_symlink:
            raise UnsafePathError(f"symlink zip member: {name}")
        norm = normalize_rel_path(name)
        yield info, norm


def extract_zip_safe(
    zip_path: Path | str,
    dest_dir: Path | str,
    *,
    skip_predicate=None,
) -> list[str]:
    """Extract allowed members under dest_dir. Returns list of relative paths written."""
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    assert_no_reparse_points(dest)
    written: list[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info, norm in iter_safe_members(zf):
            if skip_predicate and skip_predicate(norm):
                continue
            target = resolve_under(dest, norm)
            assert_no_reparse_points(target.parent)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as out:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
            written.append(norm)
    return written


def zip_inventory(zip_path: Path | str) -> list[dict]:
    """Return [{path, size}] for safe file members (size = uncompressed)."""
    out: list[dict] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info, norm in iter_safe_members(zf):
            out.append({"path": norm, "size": int(info.file_size)})
    return out
