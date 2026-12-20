"""NTFS USN Change Journal reader for live metadata updates (admin volume handle)."""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from app.indexer.ntfs_mft import (
    FILE_ATTRIBUTE_DIRECTORY,
    GENERIC_READ,
    FILE_SHARE_DELETE,
    FILE_SHARE_READ,
    FILE_SHARE_WRITE,
    INVALID_HANDLE_VALUE,
    OPEN_EXISTING,
    USN_RECORD_V2_HEADER,
    _open_volume,
    drive_letter_of,
    filetime_to_unix,
    is_ntfs_volume,
    kernel32,
)

logger = logging.getLogger(__name__)

# CTL_CODE(FILE_DEVICE_FILE_SYSTEM, 61, METHOD_BUFFERED, FILE_ANY_ACCESS)
FSCTL_QUERY_USN_JOURNAL = 0x000900F4
# CTL_CODE(..., 46, METHOD_NEITHER, FILE_ANY_ACCESS)
FSCTL_READ_USN_JOURNAL = 0x000900BB

# Reason flags of interest
USN_REASON_FILE_CREATE = 0x00000100
USN_REASON_FILE_DELETE = 0x00000200
USN_REASON_DATA_EXTEND = 0x00000002
USN_REASON_DATA_OVERWRITE = 0x00000001
USN_REASON_DATA_TRUNCATION = 0x00000004
USN_REASON_BASIC_INFO_CHANGE = 0x00008000
USN_REASON_RENAME_OLD_NAME = 0x00001000
USN_REASON_RENAME_NEW_NAME = 0x00002000
USN_REASON_CLOSE = 0x80000000

INTERESTING_REASONS = (
    USN_REASON_FILE_CREATE
    | USN_REASON_FILE_DELETE
    | USN_REASON_DATA_EXTEND
    | USN_REASON_DATA_OVERWRITE
    | USN_REASON_DATA_TRUNCATION
    | USN_REASON_BASIC_INFO_CHANGE
    | USN_REASON_RENAME_OLD_NAME
    | USN_REASON_RENAME_NEW_NAME
)


class USN_JOURNAL_DATA_V0(ctypes.Structure):
    _fields_ = [
        ("UsnJournalID", ctypes.c_uint64),
        ("FirstUsn", ctypes.c_int64),
        ("NextUsn", ctypes.c_int64),
        ("LowestValidUsn", ctypes.c_int64),
        ("MaxUsn", ctypes.c_int64),
        ("MaximumSize", ctypes.c_uint64),
        ("AllocationDelta", ctypes.c_uint64),
    ]


class READ_USN_JOURNAL_DATA_V0(ctypes.Structure):
    _fields_ = [
        ("StartUsn", ctypes.c_int64),
        ("ReasonMask", wintypes.DWORD),
        ("ReturnOnlyOnClose", wintypes.DWORD),
        ("Timeout", ctypes.c_uint64),
        ("BytesToWaitFor", ctypes.c_uint64),
        ("UsnJournalID", ctypes.c_uint64),
    ]


@dataclass(frozen=True)
class UsnChange:
    """One interesting filesystem change from the journal."""

    usn: int
    frn: int
    parent_frn: int
    filename: str
    reason: int
    attributes: int
    timestamp_unix: int
    is_dir: bool
    is_create: bool
    is_delete: bool
    is_rename_old: bool
    is_rename_new: bool
    is_data_change: bool


@dataclass
class UsnJournalState:
    letter: str
    journal_id: int
    next_usn: int
    needs_reconcile: bool = False


def parse_usn_records(buf: bytes, *, skip_leading_usn: bool = True) -> list[UsnChange]:
    """Parse a buffer of packed USN_RECORD_V2 structures.

    If skip_leading_usn is True, the first 8 bytes are the next USN (as returned by
    FSCTL_READ_USN_JOURNAL) and are skipped.
    """
    records: list[UsnChange] = []
    offset = 8 if skip_leading_usn and len(buf) >= 8 else 0
    header_size = ctypes.sizeof(USN_RECORD_V2_HEADER)
    while offset + header_size <= len(buf):
        rec_len = int.from_bytes(buf[offset : offset + 4], "little")
        if rec_len < header_size or offset + rec_len > len(buf):
            break
        if rec_len % 8 != 0:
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
        name = (
            chunk[name_off : name_off + name_len]
            .decode("utf-16-le", errors="replace")
            .split("\x00", 1)[0]
        )
        reason = int(hdr.Reason)
        if not (reason & INTERESTING_REASONS):
            offset += rec_len
            continue
        attrs = int(hdr.FileAttributes)
        records.append(
            UsnChange(
                usn=int(hdr.Usn),
                frn=int(hdr.FileReferenceNumber),
                parent_frn=int(hdr.ParentFileReferenceNumber),
                filename=name,
                reason=reason,
                attributes=attrs,
                timestamp_unix=filetime_to_unix(int(hdr.TimeStamp)),
                is_dir=bool(attrs & FILE_ATTRIBUTE_DIRECTORY),
                is_create=bool(reason & USN_REASON_FILE_CREATE),
                is_delete=bool(reason & USN_REASON_FILE_DELETE),
                is_rename_old=bool(reason & USN_REASON_RENAME_OLD_NAME),
                is_rename_new=bool(reason & USN_REASON_RENAME_NEW_NAME),
                is_data_change=bool(
                    reason
                    & (
                        USN_REASON_DATA_EXTEND
                        | USN_REASON_DATA_OVERWRITE
                        | USN_REASON_DATA_TRUNCATION
                        | USN_REASON_BASIC_INFO_CHANGE
                    )
                ),
            )
        )
        offset += rec_len
    return records


def query_journal(letter: str) -> UsnJournalState | None:
    handle = _open_volume(letter)
    if handle is None:
        return None
    try:
        data = USN_JOURNAL_DATA_V0()
        returned = wintypes.DWORD(0)
        ok = kernel32.DeviceIoControl(
            handle,
            FSCTL_QUERY_USN_JOURNAL,
            None,
            0,
            ctypes.byref(data),
            ctypes.sizeof(data),
            ctypes.byref(returned),
            None,
        )
        if not ok:
            logger.debug(
                "FSCTL_QUERY_USN_JOURNAL failed on %s: %s",
                letter,
                ctypes.get_last_error(),
            )
            return None
        return UsnJournalState(
            letter=letter.upper(),
            journal_id=int(data.UsnJournalID),
            next_usn=int(data.NextUsn),
        )
    finally:
        kernel32.CloseHandle(handle)


def read_journal_changes(
    state: UsnJournalState,
    *,
    wait_ms: int = 0,
    bytes_to_wait: int = 1,
    buffer_size: int = 256 * 1024,
) -> tuple[UsnJournalState, list[UsnChange]]:
    """Read journal from state.next_usn; return updated state + changes.

    wait_ms=0 → non-blocking (Timeout=0). For overlapped wait use BytesToWaitFor.
    """
    handle = _open_volume(state.letter)
    if handle is None:
        return state, []
    try:
        read = READ_USN_JOURNAL_DATA_V0(
            StartUsn=state.next_usn,
            ReasonMask=INTERESTING_REASONS | USN_REASON_CLOSE,
            ReturnOnlyOnClose=0,
            Timeout=max(0, wait_ms) * 10_000,  # 100ns units if used; 0 = return now
            BytesToWaitFor=bytes_to_wait if wait_ms > 0 else 0,
            UsnJournalID=state.journal_id,
        )
        buffer = ctypes.create_string_buffer(buffer_size)
        returned = wintypes.DWORD(0)
        ok = kernel32.DeviceIoControl(
            handle,
            FSCTL_READ_USN_JOURNAL,
            ctypes.byref(read),
            ctypes.sizeof(read),
            buffer,
            buffer_size,
            ctypes.byref(returned),
            None,
        )
        if not ok:
            err = ctypes.get_last_error()
            # Journal may have wrapped / id changed
            logger.warning(
                "FSCTL_READ_USN_JOURNAL err=%s on %s — marking needs_reconcile",
                err,
                state.letter,
            )
            refreshed = query_journal(state.letter)
            if refreshed is None:
                return (
                    UsnJournalState(
                        letter=state.letter,
                        journal_id=state.journal_id,
                        next_usn=state.next_usn,
                        needs_reconcile=True,
                    ),
                    [],
                )
            return (
                UsnJournalState(
                    letter=refreshed.letter,
                    journal_id=refreshed.journal_id,
                    next_usn=refreshed.next_usn,
                    needs_reconcile=True,
                ),
                [],
            )

        raw = buffer.raw[: returned.value]
        if len(raw) < 8:
            return state, []
        next_usn = int.from_bytes(raw[0:8], "little", signed=True)
        changes = parse_usn_records(raw, skip_leading_usn=True)
        new_state = UsnJournalState(
            letter=state.letter,
            journal_id=state.journal_id,
            next_usn=next_usn,
            needs_reconcile=False,
        )
        return new_state, changes
    finally:
        kernel32.CloseHandle(handle)


def resolve_path_by_frn(letter: str, frn: int) -> str | None:
    """Resolve FRN to path via OpenFileById + GetFinalPathNameByHandle."""
    # FILE_ID_DESCRIPTOR
    class FILE_ID_DESCRIPTOR(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("Type", wintypes.DWORD),  # FileIdType = 0
            ("FileId", ctypes.c_int64),
        ]

    OpenFileById = kernel32.OpenFileById
    OpenFileById.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(FILE_ID_DESCRIPTOR),
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    OpenFileById.restype = wintypes.HANDLE

    GetFinalPathNameByHandleW = kernel32.GetFinalPathNameByHandleW
    GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    GetFinalPathNameByHandleW.restype = wintypes.DWORD

    vol = _open_volume(letter)
    if vol is None:
        return None
    try:
        desc = FILE_ID_DESCRIPTOR(
            dwSize=ctypes.sizeof(FILE_ID_DESCRIPTOR),
            Type=0,  # FileIdType
            FileId=ctypes.c_int64(frn),
        )
        handle = OpenFileById(
            vol,
            ctypes.byref(desc),
            GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            None,
            0,
        )
        if handle == INVALID_HANDLE_VALUE or handle is None:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            n = GetFinalPathNameByHandleW(handle, buf, 1024, 0)
            if n == 0 or n >= 1024:
                return None
            path = buf.value
            # \\?\C:\... → C:\...
            if path.startswith("\\\\?\\UNC\\"):
                return "\\" + path[7:]
            if path.startswith("\\\\?\\"):
                return path[4:]
            return path
        finally:
            kernel32.CloseHandle(handle)
    finally:
        kernel32.CloseHandle(vol)


def path_from_parent_frn(letter: str, parent_frn: int, filename: str) -> str | None:
    """Rebuild a path when the file FRN is gone but the parent folder still resolves."""
    if not filename:
        return None
    parent = resolve_path_by_frn(letter, parent_frn)
    if not parent:
        return None
    return str(Path(parent) / filename)


def collect_changed_paths(
    state: UsnJournalState,
    scan_roots: list[str],
    *,
    wait_ms: int = 0,
    resolve=resolve_path_by_frn,
    from_parent=path_from_parent_frn,
) -> tuple[UsnJournalState, list[str], list[str], list[str]]:
    """Return (new_state, upsert, deleted, roots_needing_rescan).

    Deleted/renamed-old may only have filenames; recover via parent FRN when possible.
    Directory changes mark the deepest matching scan root for a later walk.
    """
    from app.indexer.indexer import _path_under_root

    new_state, changes = read_journal_changes(state, wait_ms=wait_ms)
    if not changes:
        return new_state, [], [], []

    roots = [str(Path(r)) for r in scan_roots]
    letter = state.letter
    upsert: list[str] = []
    deleted: list[str] = []
    rescan_roots: list[str] = []
    seen_up: set[str] = set()
    seen_del: set[str] = set()
    seen_rescan: set[str] = set()

    def under_roots(path: str) -> bool:
        return any(_path_under_root(path, root) for root in roots)

    def deepest_root(path: str) -> str | None:
        best = None
        best_len = -1
        for root in roots:
            if not _path_under_root(path, root):
                continue
            length = len(Path(root).as_posix().rstrip("/"))
            if length > best_len:
                best = root
                best_len = length
        return best

    def mark_rescan(path: str) -> None:
        root = deepest_root(path)
        if root and root not in seen_rescan:
            seen_rescan.add(root)
            rescan_roots.append(root)

    for ch in changes:
        path = resolve(letter, ch.frn)
        if path is None and (ch.is_delete or ch.is_rename_old or ch.is_dir):
            path = from_parent(letter, ch.parent_frn, ch.filename)
        if ch.is_dir:
            if path and under_roots(path):
                if ch.is_delete or ch.is_rename_old:
                    if path not in seen_del:
                        deleted.append(path)
                        seen_del.add(path)
                elif path not in seen_up:
                    upsert.append(path)
                    seen_up.add(path)
                mark_rescan(path)
            elif ch.filename:
                # Directory moved away from a resolvable FRN — ask each covered root.
                for root in roots:
                    if root not in seen_rescan:
                        seen_rescan.add(root)
                        rescan_roots.append(root)
            continue
        if ch.is_delete or ch.is_rename_old:
            if path and under_roots(path) and path not in seen_del:
                deleted.append(path)
                seen_del.add(path)
            continue
        if path is None:
            continue
        if not under_roots(path):
            continue
        if path not in seen_up:
            upsert.append(path)
            seen_up.add(path)

    return new_state, upsert, deleted, rescan_roots


def start_journal_for_root(root: str | Path) -> UsnJournalState | None:
    letter = drive_letter_of(root)
    if not letter or not is_ntfs_volume(root):
        return None
    return query_journal(letter)
