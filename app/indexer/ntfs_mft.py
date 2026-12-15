"""Fast NTFS metadata enumeration via FSCTL_ENUM_USN_DATA (admin volume handle).

Does not copy Arke code. Uses documented Windows volume IOCTLs to list file
reference numbers and names without walking directories with scandir.
"""

from __future__ import annotations

import ctypes
import logging
import os
import string
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

# winioctl / winnt
GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

FILE_ATTRIBUTE_DIRECTORY = 0x10
FILE_ATTRIBUTE_REPARSE_POINT = 0x400

# CTL_CODE(FILE_DEVICE_FILE_SYSTEM=9, 44, METHOD_NEITHER=3, FILE_ANY_ACCESS=0)
FSCTL_ENUM_USN_DATA = 0x000900B3
# CTL_CODE(..., 25, METHOD_BUFFERED=0, FILE_ANY_ACCESS=0)
FSCTL_GET_NTFS_VOLUME_DATA = 0x00090064

ERROR_HANDLE_EOF = 38


class MFT_ENUM_DATA_V0(ctypes.Structure):
    _fields_ = [
        ("StartFileReferenceNumber", ctypes.c_uint64),
        ("LowUsn", ctypes.c_int64),
        ("HighUsn", ctypes.c_int64),
    ]


class USN_RECORD_V2_HEADER(ctypes.Structure):
    """Fixed header of USN_RECORD_V2 (before variable FileName).

    Must be 60 bytes (Windows layout); default ctypes alignment pads to 64.
    """

    _pack_ = 1
    _fields_ = [
        ("RecordLength", wintypes.DWORD),
        ("MajorVersion", wintypes.WORD),
        ("MinorVersion", wintypes.WORD),
        ("FileReferenceNumber", ctypes.c_uint64),
        ("ParentFileReferenceNumber", ctypes.c_uint64),
        ("Usn", ctypes.c_int64),
        ("TimeStamp", ctypes.c_int64),  # FILETIME
        ("Reason", wintypes.DWORD),
        ("SourceInfo", wintypes.DWORD),
        ("SecurityId", wintypes.DWORD),
        ("FileAttributes", wintypes.DWORD),
        ("FileNameLength", wintypes.WORD),
        ("FileNameOffset", wintypes.WORD),
    ]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.DeviceIoControl.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
]
kernel32.DeviceIoControl.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.GetVolumePathNameW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPWSTR,
    wintypes.DWORD,
]
kernel32.GetVolumePathNameW.restype = wintypes.BOOL
kernel32.GetVolumeInformationW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPWSTR,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPWSTR,
    wintypes.DWORD,
]
kernel32.GetVolumeInformationW.restype = wintypes.BOOL


@dataclass(frozen=True)
class MftEntry:
    """One enumerated NTFS object with a resolved path under a volume root."""

    filepath: str
    filename: str
    parent_path: str
    extension: str
    modified_time: int  # unix seconds from USN TimeStamp (approx) or 0
    file_size: int  # 0 from ENUM; filled later via stat if needed
    is_dir: bool
    frn: int
    parent_frn: int
    attributes: int


@dataclass
class _RawRecord:
    frn: int
    parent: int
    name: str
    attributes: int
    timestamp: int  # FILETIME


def drive_letter_of(path: str | Path) -> str | None:
    """Return 'C' for paths on a local drive, else None."""
    p = Path(path)
    try:
        resolved = p.resolve()
    except OSError:
        resolved = p
    s = str(resolved)
    if len(s) >= 2 and s[1] == ":" and s[0].upper() in string.ascii_uppercase:
        return s[0].upper()
    return None


def is_ntfs_volume(root: str | Path) -> bool:
    letter = drive_letter_of(root)
    if not letter:
        return False
    root_path = f"{letter}:\\"
    fs_name = ctypes.create_unicode_buffer(32)
    ok = kernel32.GetVolumeInformationW(
        root_path, None, 0, None, None, None, fs_name, 32
    )
    return bool(ok) and fs_name.value.upper() == "NTFS"


def volume_open_available(letter: str) -> bool:
    """True if \\\\.\\X: can be opened (typically requires elevation)."""
    handle = _open_volume(letter)
    if handle is None:
        return False
    kernel32.CloseHandle(handle)
    return True


def _open_volume(letter: str) -> wintypes.HANDLE | None:
    name = f"\\\\.\\{letter}:"
    handle = kernel32.CreateFileW(
        name,
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None,
        OPEN_EXISTING,
        0,
        None,
    )
    if handle == INVALID_HANDLE_VALUE or handle is None:
        err = ctypes.get_last_error()
        logger.debug("Cannot open volume %s (err=%s) — need admin?", name, err)
        return None
    return handle


def filetime_to_unix(filetime: int) -> int:
    """FILETIME (100ns since 1601) → unix seconds; 0 if invalid."""
    if filetime <= 0:
        return 0
    # 116_444_736_000_000_000 = FILETIME of unix epoch
    try:
        return max(0, (filetime - 116_444_736_000_000_000) // 10_000_000)
    except Exception:
        return 0


def parse_usn_enum_buffer(buf: bytes) -> tuple[int, list[_RawRecord]]:
    """Parse FSCTL_ENUM_USN_DATA output → (next_start_frn, records).

    Pure function for unit tests with synthetic buffers.
    """
    if len(buf) < 8:
        return 0, []
    next_frn = int.from_bytes(buf[0:8], "little")
    records: list[_RawRecord] = []
    offset = 8
    header_size = ctypes.sizeof(USN_RECORD_V2_HEADER)
    while offset + header_size <= len(buf):
        rec_len = int.from_bytes(buf[offset : offset + 4], "little")
        if rec_len < header_size or offset + rec_len > len(buf) or rec_len % 8 != 0:
            break
        major = int.from_bytes(buf[offset + 4 : offset + 6], "little")
        if major not in (2, 3):
            offset += rec_len
            continue
        chunk = buf[offset : offset + rec_len]
        hdr = USN_RECORD_V2_HEADER.from_buffer_copy(chunk[:header_size])
        name_off = hdr.FileNameOffset
        name_len = hdr.FileNameLength
        if name_off + name_len > rec_len or name_len % 2 != 0:
            offset += rec_len
            continue
        name_bytes = chunk[name_off : name_off + name_len]
        try:
            name = name_bytes.decode("utf-16-le", errors="replace")
        except Exception:
            offset += rec_len
            continue
        # Strip NUL if present
        name = name.split("\x00", 1)[0]
        if name:
            records.append(
                _RawRecord(
                    frn=int(hdr.FileReferenceNumber),
                    parent=int(hdr.ParentFileReferenceNumber),
                    name=name,
                    attributes=int(hdr.FileAttributes),
                    timestamp=int(hdr.TimeStamp),
                )
            )
        offset += rec_len
    return next_frn, records


def _enumerate_raw(letter: str) -> list[_RawRecord] | None:
    handle = _open_volume(letter)
    if handle is None:
        return None
    try:
        out: list[_RawRecord] = []
        start = 0
        buf_size = 1024 * 1024
        buffer = ctypes.create_string_buffer(buf_size)
        returned = wintypes.DWORD(0)
        while True:
            med = MFT_ENUM_DATA_V0(
                StartFileReferenceNumber=start,
                LowUsn=0,
                HighUsn=0x7FFFFFFFFFFFFFFF,
            )
            ok = kernel32.DeviceIoControl(
                handle,
                FSCTL_ENUM_USN_DATA,
                ctypes.byref(med),
                ctypes.sizeof(med),
                buffer,
                buf_size,
                ctypes.byref(returned),
                None,
            )
            if not ok:
                err = ctypes.get_last_error()
                if err == ERROR_HANDLE_EOF and out:
                    break
                if err == ERROR_HANDLE_EOF:
                    break
                logger.warning("FSCTL_ENUM_USN_DATA failed on %s: err=%s", letter, err)
                return None if not out else out
            raw = buffer.raw[: returned.value]
            next_frn, batch = parse_usn_enum_buffer(raw)
            out.extend(batch)
            if next_frn == start or not batch:
                # Progress or empty — stop if next didn't advance with no records
                if not batch:
                    break
            start = next_frn
            if returned.value <= 8:
                break
        return out
    finally:
        kernel32.CloseHandle(handle)


def _build_paths(
    records: list[_RawRecord],
    volume_root: str,
) -> dict[int, str]:
    """Map FRN → full path under volume_root (e.g. 'C:\\')."""
    by_frn = {r.frn: r for r in records}
    # Also index by MFT record number (low 48 bits) for parent links that use sequence
    by_record: dict[int, _RawRecord] = {}
    for r in records:
        by_record[r.frn & 0xFFFFFFFFFFFF] = r

    cache: dict[int, str | None] = {}

    def resolve(frn: int, depth: int = 0) -> str | None:
        if frn in cache:
            return cache[frn]
        if depth > 64:
            cache[frn] = None
            return None
        rec = by_frn.get(frn) or by_record.get(frn & 0xFFFFFFFFFFFF)
        if rec is None:
            cache[frn] = None
            return None
        # Volume root directory often has parent pointing to self
        parent_path = resolve(rec.parent, depth + 1)
        if parent_path is None:
            # Treat as volume root child when parent missing / self
            if rec.parent == frn or (rec.parent & 0xFFFFFFFFFFFF) == (frn & 0xFFFFFFFFFFFF):
                path = volume_root.rstrip("\\/") + "\\" + rec.name
            elif (rec.parent & 0xFFFFFFFFFFFF) == 5:
                # MFT root record 5
                path = volume_root.rstrip("\\/") + "\\" + rec.name
            else:
                cache[frn] = None
                return None
        else:
            path = parent_path.rstrip("\\/") + "\\" + rec.name
        cache[frn] = path
        return path

    # Seed root record 5 as volume root
    for r in records:
        if (r.frn & 0xFFFFFFFFFFFF) == 5:
            cache[r.frn] = volume_root.rstrip("\\/") + "\\"
            cache[5] = volume_root.rstrip("\\/") + "\\"

    paths: dict[int, str] = {}
    for r in records:
        p = resolve(r.frn)
        if p:
            paths[r.frn] = p
    return paths


def _path_under_root(path: str, root: str) -> bool:
    path_n = os.path.normcase(os.path.normpath(path))
    root_n = os.path.normcase(os.path.normpath(root))
    if path_n == root_n:
        return True
    return path_n.startswith(root_n.rstrip("\\/") + os.sep)


def iter_mft_files(
    root: str | Path,
    *,
    excluded_directories: list[str] | None = None,
    excluded_extensions: list[str] | None = None,
    excluded_patterns: list[str] | None = None,
    extra_paths_to_skip: set[str] | None = None,
    stat_sizes: bool = True,
) -> list[MftEntry] | None:
    """Enumerate files under root via MFT. Returns None if unavailable (fallback to scandir).

    Only files (not directories) are returned, matching scanner.iter_files behaviour.
    """
    from app.utils.file_utils import should_exclude_dir, should_exclude_file

    root_path = str(Path(root))
    letter = drive_letter_of(root_path)
    if not letter or not is_ntfs_volume(root_path):
        return None

    raw = _enumerate_raw(letter)
    if raw is None:
        return None

    volume_root = f"{letter}:\\"
    paths = _build_paths(raw, volume_root)
    excluded_directories = excluded_directories or []
    excluded_extensions = excluded_extensions or []
    excluded_patterns = excluded_patterns or []
    skip = extra_paths_to_skip or set()

    by_frn = {r.frn: r for r in raw}
    results: list[MftEntry] = []

    for frn, full in paths.items():
        rec = by_frn.get(frn)
        if rec is None:
            continue
        if not _path_under_root(full, root_path):
            continue
        if rec.attributes & FILE_ATTRIBUTE_DIRECTORY:
            continue
        # Skip reparse-point files optionally — still index as files if not dir
        name = rec.name
        ext = Path(name).suffix.lower()
        parent = str(Path(full).parent)

        # Directory exclusion along path
        try:
            rel_parts = Path(full).relative_to(Path(root_path)).parts
        except ValueError:
            rel_parts = Path(full).parts
        excluded = False
        for part in rel_parts[:-1]:
            if should_exclude_dir(part, excluded_directories):
                excluded = True
                break
        if excluded:
            continue

        if should_exclude_file(
            name,
            ext,
            excluded_extensions=excluded_extensions,
            excluded_patterns=excluded_patterns,
            extra_paths_to_skip=skip,
            filepath=full,
        ):
            continue

        mtime = filetime_to_unix(rec.timestamp)
        size = 0
        if stat_sizes:
            try:
                st = os.stat(full)
                size = int(st.st_size)
                mtime = int(st.st_mtime)
            except OSError:
                # Keep journal timestamp; size 0
                pass

        results.append(
            MftEntry(
                filepath=full,
                filename=name,
                parent_path=parent,
                extension=ext,
                modified_time=mtime,
                file_size=size,
                is_dir=False,
                frn=frn,
                parent_frn=rec.parent,
                attributes=rec.attributes,
            )
        )

    logger.info(
        "MFT enum %s: %d records → %d files under %s",
        letter,
        len(raw),
        len(results),
        root_path,
    )
    return results


def mft_entries_to_scanned(entries: list[MftEntry]):
    """Convert to scanner.ScannedFile list."""
    from app.indexer.scanner import ScannedFile

    return [
        ScannedFile(
            filepath=e.filepath,
            filename=e.filename,
            parent_path=e.parent_path,
            extension=e.extension,
            modified_time=e.modified_time,
            file_size=e.file_size,
        )
        for e in entries
    ]
