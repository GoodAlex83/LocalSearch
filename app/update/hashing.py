"""Streaming SHA-256 helpers for update files."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Callable

Progress = Callable[[int, int], None]


def sha256_file(path: Path | str, *, on_progress: Progress | None = None) -> str:
    p = Path(path)
    total = p.stat().st_size if p.is_file() else 0
    h = hashlib.sha256()
    done = 0
    with p.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            done += len(chunk)
            if on_progress and total:
                on_progress(done, total)
    return h.hexdigest()


def copy_file_hashed(
    source: Path | str,
    dest: Path | str,
    *,
    on_progress: Progress | None = None,
) -> str:
    """Copy a file and compute SHA-256 in one pass so the source is not read twice."""
    src = Path(source)
    dst = Path(dest)
    dst.parent.mkdir(parents=True, exist_ok=True)
    total = src.stat().st_size if src.is_file() else 0
    digest = hashlib.sha256()
    done = 0
    with src.open("rb") as reader, dst.open("wb") as writer:
        while True:
            chunk = reader.read(1024 * 1024)
            if not chunk:
                break
            writer.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            if on_progress and total:
                on_progress(done, total)
    try:
        shutil.copystat(src, dst, follow_symlinks=True)
    except OSError:
        pass
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
