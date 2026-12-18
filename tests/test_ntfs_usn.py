"""Unit tests for USN / MFT buffer parsing (no admin required)."""

from __future__ import annotations

import struct

import pytest

from app.indexer.ntfs_mft import filetime_to_unix, parse_usn_enum_buffer
from app.indexer.ntfs_usn import (
    FILE_ATTRIBUTE_DIRECTORY,
    USN_REASON_DATA_OVERWRITE,
    USN_REASON_FILE_CREATE,
    USN_REASON_FILE_DELETE,
    USN_REASON_RENAME_OLD_NAME,
    UsnChange,
    UsnJournalState,
    collect_changed_paths,
    parse_usn_records,
    path_from_parent_frn,
)


def _pack_usn_record_v2(
    *,
    frn: int,
    parent: int,
    usn: int,
    reason: int,
    name: str,
    attributes: int = 0,
    timestamp: int = 0,
) -> bytes:
    """Build a padded USN_RECORD_V2 buffer."""
    name_bytes = name.encode("utf-16-le")
    # Fixed header is 60 bytes (through FileNameOffset); FileName follows at offset 60
    header_size = 60
    name_off = header_size
    body = struct.pack(
        "<IHHQQqqIIIIHH",
        0,  # RecordLength placeholder
        2,  # MajorVersion
        0,  # MinorVersion
        frn,
        parent,
        usn,
        timestamp,
        reason,
        0,  # SourceInfo
        0,  # SecurityId
        attributes,
        len(name_bytes),
        name_off,
    )
    assert len(body) == header_size
    raw = body + name_bytes
    # Align to 8 bytes
    pad = (8 - (len(raw) % 8)) % 8
    raw = raw + (b"\x00" * pad)
    return struct.pack("<I", len(raw)) + raw[4:]


def test_parse_usn_records_create_and_delete() -> None:
    rec1 = _pack_usn_record_v2(
        frn=0x10001,
        parent=0x5,
        usn=100,
        reason=USN_REASON_FILE_CREATE,
        name="hello.txt",
    )
    rec2 = _pack_usn_record_v2(
        frn=0x10002,
        parent=0x5,
        usn=101,
        reason=USN_REASON_FILE_DELETE,
        name="bye.doc",
        attributes=0,
    )
    # READ_USN_JOURNAL style: leading next-USN qword
    buf = struct.pack("<q", 200) + rec1 + rec2
    changes = parse_usn_records(buf, skip_leading_usn=True)
    assert len(changes) == 2
    assert changes[0].filename == "hello.txt"
    assert changes[0].is_create
    assert not changes[0].is_delete
    assert changes[1].filename == "bye.doc"
    assert changes[1].is_delete
    assert changes[0].frn == 0x10001
    assert changes[1].parent_frn == 0x5


def test_parse_usn_records_skips_uninteresting_reason() -> None:
    # ACL / security-only reason not in INTERESTING_REASONS alone
    rec = _pack_usn_record_v2(
        frn=1,
        parent=5,
        usn=1,
        reason=0x00000800,  # USN_REASON_SECURITY_CHANGE
        name="sec.txt",
    )
    buf = struct.pack("<q", 2) + rec
    assert parse_usn_records(buf) == []


def test_parse_usn_records_data_change() -> None:
    rec = _pack_usn_record_v2(
        frn=9,
        parent=5,
        usn=50,
        reason=USN_REASON_DATA_OVERWRITE,
        name="data.bin",
    )
    changes = parse_usn_records(rec, skip_leading_usn=False)
    assert len(changes) == 1
    assert changes[0].is_data_change
    assert changes[0].filename == "data.bin"


def test_parse_usn_enum_buffer() -> None:
    rec = _pack_usn_record_v2(
        frn=0xABC,
        parent=5,
        usn=0,
        reason=0,
        name=" enumerated.txt ",
    )
    # ENUM output: next StartFileReferenceNumber + records
    next_frn = 0xDEAD
    buf = struct.pack("<Q", next_frn) + rec
    nxt, records = parse_usn_enum_buffer(buf)
    assert nxt == next_frn
    assert len(records) == 1
    assert records[0].name == " enumerated.txt "
    assert records[0].frn == 0xABC


def test_filetime_to_unix_epoch() -> None:
    # Unix epoch in FILETIME
    assert filetime_to_unix(116444736000000000) == 0
    assert filetime_to_unix(0) == 0
    # ~2020-01-01
    ft = 132223104000000000  # approx
    assert filetime_to_unix(ft) > 1_500_000_000


def test_parse_empty_buffers() -> None:
    assert parse_usn_records(b"") == []
    assert parse_usn_records(b"\x00" * 7) == []
    nxt, recs = parse_usn_enum_buffer(b"\x00" * 4)
    assert nxt == 0 and recs == []


def test_rename_old_recovers_path_from_parent_frn(monkeypatch) -> None:
    state = UsnJournalState(letter="D", journal_id=1, next_usn=10)
    change = UsnChange(
        usn=11,
        frn=0x99,
        parent_frn=0x5,
        filename="old.txt",
        reason=USN_REASON_RENAME_OLD_NAME,
        attributes=0,
        timestamp_unix=0,
        is_dir=False,
        is_create=False,
        is_delete=False,
        is_rename_old=True,
        is_rename_new=False,
        is_data_change=False,
    )

    def fake_read(st, wait_ms=0):
        return st, [change]

    monkeypatch.setattr("app.indexer.ntfs_usn.read_journal_changes", fake_read)
    new_state, upsert, deleted, rescan = collect_changed_paths(
        state,
        [r"D:\Docs"],
        resolve=lambda letter, frn: None,
        from_parent=lambda letter, parent, name: rf"D:\Docs\{name}",
    )
    assert deleted == [r"D:\Docs\old.txt"]
    assert upsert == []
    assert rescan == []
    assert new_state is state


def test_directory_change_marks_the_matching_root(monkeypatch) -> None:
    state = UsnJournalState(letter="D", journal_id=1, next_usn=10)
    change = UsnChange(
        usn=12,
        frn=0x50,
        parent_frn=0x5,
        filename="subdir",
        reason=USN_REASON_FILE_CREATE,
        attributes=FILE_ATTRIBUTE_DIRECTORY,
        timestamp_unix=0,
        is_dir=True,
        is_create=True,
        is_delete=False,
        is_rename_old=False,
        is_rename_new=False,
        is_data_change=False,
    )

    monkeypatch.setattr(
        "app.indexer.ntfs_usn.read_journal_changes",
        lambda st, wait_ms=0: (st, [change]),
    )
    _state, upsert, deleted, rescan = collect_changed_paths(
        state,
        [r"D:\Docs", r"D:\Docs\deep"],
        resolve=lambda letter, frn: r"D:\Docs\deep\subdir",
        from_parent=lambda *_a: None,
    )
    assert upsert == [r"D:\Docs\deep\subdir"]
    assert deleted == []
    assert rescan == [r"D:\Docs\deep"]


def test_path_from_parent_frn_joins_name(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.indexer.ntfs_usn.resolve_path_by_frn",
        lambda letter, frn: r"D:\Docs",
    )
    assert path_from_parent_frn("D", 5, "a.txt") == r"D:\Docs\a.txt"


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows only")
def test_is_ntfs_volume_system_drive() -> None:
    from app.indexer.ntfs_mft import is_ntfs_volume

    # System drive is almost always NTFS on modern Windows
    assert is_ntfs_volume("C:\\") is True


@pytest.mark.admin
@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows only")
def test_mft_enum_requires_admin_or_skips() -> None:
    """Integration: under admin, ENUM should return some files for C:\\Windows."""
    from app.indexer.ntfs_mft import iter_mft_files, volume_open_available

    if not volume_open_available("C"):
        pytest.skip("Volume handle requires elevation")
    entries = iter_mft_files(
        r"C:\Windows",
        excluded_directories=["WinSxS", "assembly", "System32"],
        excluded_extensions=[],
        excluded_patterns=[],
        stat_sizes=False,
    )
    assert entries is not None
    assert len(entries) > 0
