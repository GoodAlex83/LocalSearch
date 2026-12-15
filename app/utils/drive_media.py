"""Detect HDD vs SSD and suggest a quieter home for the index database."""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import string
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

# Win32 GetDriveType
DRIVE_UNKNOWN = 0
DRIVE_NO_ROOT_DIR = 1
DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3
DRIVE_REMOTE = 4
DRIVE_CDROM = 5
DRIVE_RAMDISK = 6


@dataclass(frozen=True)
class DriveInfo:
    letter: str  # "D"
    root: str  # "D:\\"
    drive_type: int
    is_fixed: bool
    is_hdd: bool
    is_ssd: bool
    free_bytes: int
    total_bytes: int

    @property
    def media_label(self) -> str:
        if self.is_hdd:
            return "HDD"
        if self.is_ssd:
            return "SSD"
        if self.drive_type == DRIVE_REMOTE:
            return "мережевий"
        if self.drive_type == DRIVE_REMOVABLE:
            return "знімний"
        return "невідомий"


def _get_drive_type(root: str) -> int:
    if os.name != "nt":
        return DRIVE_UNKNOWN
    try:
        return int(ctypes.windll.kernel32.GetDriveTypeW(root))  # type: ignore[attr-defined]
    except Exception:
        return DRIVE_UNKNOWN


def _has_seek_penalty(letter: str) -> bool | None:
    """True = rotational HDD, False = SSD-like, None = unknown.

    Uses IOCTL_STORAGE_QUERY_PROPERTY / StorageDeviceSeekPenaltyProperty when available.
    """
    if os.name != "nt":
        return None
    try:
        import ctypes.wintypes as wt

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        path = f"\\\\.\\{letter}:"
        handle = kernel32.CreateFileW(
            path,
            0,  # no read/write — query only
            0x00000003,  # FILE_SHARE_READ|WRITE
            None,
            3,  # OPEN_EXISTING
            0,
            None,
        )
        INVALID = ctypes.c_void_p(-1).value
        if handle is None or handle == INVALID or handle == -1:
            return None

        # STORAGE_PROPERTY_QUERY
        class STORAGE_PROPERTY_QUERY(ctypes.Structure):
            _fields_ = [
                ("PropertyId", ctypes.c_int32),
                ("QueryType", ctypes.c_int32),
                ("AdditionalParameters", ctypes.c_byte * 1),
            ]

        class DEVICE_SEEK_PENALTY_DESCRIPTOR(ctypes.Structure):
            _fields_ = [
                ("Version", wt.DWORD),
                ("Size", wt.DWORD),
                ("IncursSeekPenalty", wt.BOOLEAN),
            ]

        query = STORAGE_PROPERTY_QUERY()
        query.PropertyId = 7  # StorageDeviceSeekPenaltyProperty
        query.QueryType = 0  # PropertyStandardQuery
        out = DEVICE_SEEK_PENALTY_DESCRIPTOR()
        returned = wt.DWORD(0)
        IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400
        ok = kernel32.DeviceIoControl(
            handle,
            IOCTL_STORAGE_QUERY_PROPERTY,
            ctypes.byref(query),
            ctypes.sizeof(query),
            ctypes.byref(out),
            ctypes.sizeof(out),
            ctypes.byref(returned),
            None,
        )
        kernel32.CloseHandle(handle)
        if not ok:
            return None
        return bool(out.IncursSeekPenalty)
    except Exception:
        logger.debug("Seek penalty query failed for %s", letter, exc_info=True)
        return None


def list_fixed_drives() -> list[DriveInfo]:
    """Fixed local drives with media type and free space."""
    drives: list[DriveInfo] = []
    for ch in string.ascii_uppercase:
        root = f"{ch}:\\"
        if not os.path.exists(root):
            continue
        dtype = _get_drive_type(root)
        if dtype != DRIVE_FIXED:
            continue
        try:
            usage = shutil.disk_usage(root)
            free_b, total_b = usage.free, usage.total
        except OSError:
            free_b, total_b = 0, 0
        penalty = _has_seek_penalty(ch)
        is_hdd = penalty is True
        is_ssd = penalty is False
        drives.append(
            DriveInfo(
                letter=ch,
                root=root,
                drive_type=dtype,
                is_fixed=True,
                is_hdd=is_hdd,
                is_ssd=is_ssd,
                free_bytes=free_b,
                total_bytes=total_b,
            )
        )
    # Prefer HDD first, then largest free space
    drives.sort(key=lambda d: (0 if d.is_hdd else 1 if d.is_ssd else 2, -d.free_bytes))
    return drives


def suggest_hdd_index_path(
    *,
    min_free_bytes: int = 2 * 1024 * 1024 * 1024,
    exclude_roots: set[str] | None = None,
) -> Path | None:
    """Best HDD path for file_cache.db, or None if no suitable HDD."""
    exclude = {r.upper().rstrip("\\/") for r in (exclude_roots or set())}
    for d in list_fixed_drives():
        if not d.is_hdd:
            continue
        if d.free_bytes < min_free_bytes:
            continue
        root_key = d.root.rstrip("\\/").upper()
        if root_key in exclude:
            continue
        return Path(d.root) / "LocalSearch" / "data" / "file_cache.db"
    return None


def is_under_localappdata(path: Path | str) -> bool:
    try:
        p = Path(path).resolve()
        base = Path(os.environ.get("LOCALAPPDATA", "")).resolve()
        if not str(base):
            return False
        return p == base or base in p.parents
    except OSError:
        return False


def media_label_for_path(path: Path | str) -> str:
    try:
        letter = Path(path).resolve().drive[:1].upper()
    except OSError:
        return "невідомий"
    if not letter:
        return "невідомий"
    for d in list_fixed_drives():
        if d.letter == letter:
            return d.media_label
    return "невідомий"


def _copy_file_chunked(
    src: Path,
    dest: Path,
    *,
    on_progress=None,
    bytes_done: int = 0,
    bytes_total: int = 0,
    chunk_size: int = 8 * 1024 * 1024,
) -> int:
    """Copy one file in chunks; returns bytes copied. on_progress(done, total)."""
    written = 0
    with open(src, "rb") as inf, open(dest, "wb") as out:
        while True:
            chunk = inf.read(chunk_size)
            if not chunk:
                break
            out.write(chunk)
            written += len(chunk)
            if on_progress:
                on_progress(bytes_done + written, bytes_total or (bytes_done + written))
    try:
        shutil.copystat(src, dest)
    except OSError:
        pass
    return written


def sqlite_bundle_size(src: Path) -> int:
    total = 0
    for suf in ("", "-wal", "-shm"):
        p = Path(str(src) + suf) if suf else Path(src)
        if p.exists():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def move_sqlite_database(src: Path, dest: Path, *, on_progress=None) -> Path:
    """Copy/move SQLite main + WAL/SHM sidecars to dest. Returns dest path.

    on_progress(bytes_done, bytes_total) may be called from a worker thread.
    """
    src = Path(src)
    dest = Path(dest)
    if src.resolve() == dest.resolve():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)

    # Best-effort: fold WAL into main DB before copy (fewer files, consistent snapshot).
    try:
        import sqlite3

        conn = sqlite3.connect(str(src), timeout=5)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.debug("WAL checkpoint before move skipped", exc_info=True)

    suffixes = ("", "-wal", "-shm")
    pieces = []
    for suf in suffixes:
        s = Path(str(src) + suf) if suf else src
        if s.exists():
            pieces.append((s, Path(str(dest) + suf) if suf else dest))
    total = sum(p.stat().st_size for p, _ in pieces)
    done = 0
    if on_progress:
        on_progress(0, total or 1)
    for s, d in pieces:
        done += _copy_file_chunked(
            s, d, on_progress=on_progress, bytes_done=done, bytes_total=total or 1
        )
    # Remove source after successful copy
    for s, _d in pieces:
        try:
            s.unlink(missing_ok=True)
        except OSError:
            logger.debug("Could not remove old DB piece %s", s, exc_info=True)
    if on_progress:
        on_progress(total or 1, total or 1)
    return dest
