"""SQLite schema, connections, and low-level data access."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence

from app.core.models import FileRecord, ScanRoot

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 2

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS open_stats (
    file_id INTEGER PRIMARY KEY,
    open_count INTEGER NOT NULL DEFAULT 0,
    last_opened INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (file_id) REFERENCES files(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS scan_roots (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    last_scan_started INTEGER,
    last_scan_completed INTEGER,
    last_scan_id INTEGER,
    file_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    filename TEXT NOT NULL,
    filepath TEXT NOT NULL UNIQUE,
    parent_path TEXT,
    extension TEXT,
    document_type TEXT,
    modified_time INTEGER,
    file_size INTEGER,
    content TEXT,
    content_indexed INTEGER DEFAULT 0,
    index_error TEXT,
    scan_root_id INTEGER,
    last_seen_scan INTEGER,
    indexed_at INTEGER,
    FOREIGN KEY (scan_root_id) REFERENCES scan_roots(id)
);

CREATE INDEX IF NOT EXISTS idx_files_filename ON files(filename);
CREATE INDEX IF NOT EXISTS idx_files_extension ON files(extension);
CREATE INDEX IF NOT EXISTS idx_files_document_type ON files(document_type);
CREATE INDEX IF NOT EXISTS idx_files_modified_time ON files(modified_time);
CREATE INDEX IF NOT EXISTS idx_files_scan_root_id ON files(scan_root_id);
CREATE INDEX IF NOT EXISTS idx_files_last_seen_scan ON files(last_seen_scan);
CREATE INDEX IF NOT EXISTS idx_files_parent_path ON files(parent_path);

CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
    filename,
    content,
    content='files',
    content_rowid='id',
    tokenize='unicode61 remove_diacritics 0'
);
"""

FTS_TRIGGERS_SQL = """
CREATE TRIGGER IF NOT EXISTS files_ai AFTER INSERT ON files BEGIN
  INSERT INTO files_fts(rowid, filename, content)
  VALUES (new.id, new.filename, coalesce(new.content, ''));
END;

CREATE TRIGGER IF NOT EXISTS files_ad AFTER DELETE ON files BEGIN
  INSERT INTO files_fts(files_fts, rowid, filename, content)
  VALUES ('delete', old.id, old.filename, coalesce(old.content, ''));
END;

CREATE TRIGGER IF NOT EXISTS files_au AFTER UPDATE ON files BEGIN
  INSERT INTO files_fts(files_fts, rowid, filename, content)
  VALUES ('delete', old.id, old.filename, coalesce(old.content, ''));
  INSERT INTO files_fts(rowid, filename, content)
  VALUES (new.id, new.filename, coalesce(new.content, ''));
END;
"""


def apply_connection_pragmas(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA cache_size=-64000;")  # ~64MB page cache


def connect(db_path: Path | str, *, readonly: bool = False) -> sqlite3.Connection:
    if str(db_path) == ":memory:":
        conn = sqlite3.connect(":memory:", timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        apply_connection_pragmas(conn)
        return conn

    path = Path(db_path).expanduser().resolve()
    if not readonly:
        path.parent.mkdir(parents=True, exist_ok=True)
        uri = path.as_uri()
        conn = sqlite3.connect(uri, uri=True, timeout=30.0, check_same_thread=False)
    else:
        if not path.exists():
            # Create empty DB first so GUI can open before first index
            init_db(path)
        uri = path.as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    apply_connection_pragmas(conn)
    return conn


@contextmanager
def db_connection(
    db_path: Path | str, *, readonly: bool = False
) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path, readonly=readonly)
    try:
        yield conn
        if not readonly:
            conn.commit()
    except Exception:
        if not readonly:
            conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | str) -> None:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with db_connection(path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.executescript(FTS_TRIGGERS_SQL)
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            ("schema_version", str(SCHEMA_VERSION)),
        )
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)",
            ("created_at", str(int(time.time()))),
        )
        _migrate_schema(conn)
    logger.info("Database initialized at %s", path)


def ensure_db(db_path: Path | str) -> None:
    path = Path(db_path)
    if not path.exists():
        init_db(path)
        return
    with db_connection(path) as conn:
        # Ensure FTS and triggers exist (idempotent)
        conn.executescript(SCHEMA_SQL)
        conn.executescript(FTS_TRIGGERS_SQL)
        _migrate_schema(conn)


def _migrate_schema(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT value FROM meta WHERE key = 'schema_version'"
    ).fetchone()
    version = int(row[0]) if row and str(row[0]).isdigit() else 1
    if version < 2:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS open_stats (
                file_id INTEGER PRIMARY KEY,
                open_count INTEGER NOT NULL DEFAULT 0,
                last_opened INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (file_id) REFERENCES files(id) ON DELETE CASCADE
            )
            """
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            ("schema_version", "2"),
        )


def record_file_open(conn: sqlite3.Connection, file_id: int) -> None:
    now = int(time.time())
    conn.execute(
        """
        INSERT INTO open_stats(file_id, open_count, last_opened)
        VALUES (?, 1, ?)
        ON CONFLICT(file_id) DO UPDATE SET
            open_count = open_stats.open_count + 1,
            last_opened = excluded.last_opened
        """,
        (file_id, now),
    )


def record_file_open_safe(db_path: Path | str, file_id: int) -> bool:
    """Persist open_stats without raising on transient SQLite or OS errors."""
    try:
        with db_connection(db_path) as conn:
            record_file_open(conn, file_id)
        return True
    except (sqlite3.Error, OSError):
        logger.debug("Could not record open_stats for file_id=%s", file_id, exc_info=True)
        return False


def record_file_open_async(db_path: Path | str, file_id: int) -> threading.Thread:
    """Record open_stats on a background daemon thread so UI opens never block."""
    thread = threading.Thread(
        target=record_file_open_safe,
        args=(db_path, file_id),
        daemon=True,
        name="RecordFileOpen",
    )
    thread.start()
    return thread


def open_counts(conn: sqlite3.Connection, file_ids: Sequence[int]) -> dict[int, int]:
    if not file_ids:
        return {}
    placeholders = ",".join("?" * len(file_ids))
    rows = conn.execute(
        f"SELECT file_id, open_count FROM open_stats WHERE file_id IN ({placeholders})",
        list(file_ids),
    ).fetchall()
    return {int(r[0]): int(r[1]) for r in rows}


def next_scan_id(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT CAST(COALESCE(value, '0') AS INTEGER) FROM meta WHERE key = 'scan_seq'"
    ).fetchone()
    current = int(row[0]) if row else 0
    new_id = current + 1
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('scan_seq', ?)",
        (str(new_id),),
    )
    return new_id


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
        (key, value),
    )


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


# ---- Scan roots ----

def list_scan_roots(conn: sqlite3.Connection, *, enabled_only: bool = False) -> list[ScanRoot]:
    sql = "SELECT * FROM scan_roots"
    if enabled_only:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY id"
    return [_row_to_scan_root(r) for r in conn.execute(sql)]


def add_scan_root(conn: sqlite3.Connection, path: str) -> ScanRoot:
    normalized = str(Path(path))
    now = int(time.time())
    try:
        cur = conn.execute(
            "INSERT INTO scan_roots(path, enabled, created_at) VALUES (?, 1, ?)",
            (normalized, now),
        )
        root_id = int(cur.lastrowid)
    except sqlite3.IntegrityError:
        row = conn.execute(
            "SELECT * FROM scan_roots WHERE path = ?", (normalized,)
        ).fetchone()
        return _row_to_scan_root(row)
    return ScanRoot(id=root_id, path=normalized, enabled=True, created_at=now)


def update_scan_root_enabled(conn: sqlite3.Connection, root_id: int, enabled: bool) -> None:
    conn.execute(
        "UPDATE scan_roots SET enabled = ? WHERE id = ?",
        (1 if enabled else 0, root_id),
    )


def delete_scan_root(conn: sqlite3.Connection, root_id: int, *, delete_files: bool = True) -> None:
    if delete_files:
        conn.execute("DELETE FROM files WHERE scan_root_id = ?", (root_id,))
    conn.execute("DELETE FROM scan_roots WHERE id = ?", (root_id,))


def get_scan_root(conn: sqlite3.Connection, root_id: int) -> ScanRoot | None:
    row = conn.execute("SELECT * FROM scan_roots WHERE id = ?", (root_id,)).fetchone()
    return _row_to_scan_root(row) if row else None


def update_scan_root_stats(
    conn: sqlite3.Connection,
    root_id: int,
    *,
    last_scan_started: int | None = None,
    last_scan_completed: int | None = None,
    last_scan_id: int | None = None,
    file_count: int | None = None,
    error_count: int | None = None,
) -> None:
    fields: list[str] = []
    values: list[Any] = []
    if last_scan_started is not None:
        fields.append("last_scan_started = ?")
        values.append(last_scan_started)
    if last_scan_completed is not None:
        fields.append("last_scan_completed = ?")
        values.append(last_scan_completed)
    if last_scan_id is not None:
        fields.append("last_scan_id = ?")
        values.append(last_scan_id)
    if file_count is not None:
        fields.append("file_count = ?")
        values.append(file_count)
    if error_count is not None:
        fields.append("error_count = ?")
        values.append(error_count)
    if not fields:
        return
    values.append(root_id)
    conn.execute(f"UPDATE scan_roots SET {', '.join(fields)} WHERE id = ?", values)


# ---- Files ----

_FILE_COLUMNS = (
    "filename, filepath, parent_path, extension, document_type, "
    "modified_time, file_size, content, content_indexed, index_error, "
    "scan_root_id, last_seen_scan, indexed_at"
)


def get_file_by_path(conn: sqlite3.Connection, filepath: str) -> FileRecord | None:
    row = conn.execute(
        "SELECT id, " + _FILE_COLUMNS + " FROM files WHERE filepath = ?",
        (filepath,),
    ).fetchone()
    return _row_to_file(row) if row else None


def get_file_identity_by_path(
    conn: sqlite3.Connection, filepath: str
) -> tuple[int, int | None, int | None] | None:
    """Lightweight lookup for scan compare — no content column (SSD-friendly)."""
    row = conn.execute(
        "SELECT id, modified_time, file_size FROM files WHERE filepath = ?",
        (filepath,),
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT id, modified_time, file_size FROM files "
            "WHERE filepath = ? COLLATE NOCASE LIMIT 1",
            (filepath,),
        ).fetchone()
    if row is None:
        return None
    return int(row["id"]), row["modified_time"], row["file_size"]


def find_file_by_path(conn: sqlite3.Connection, filepath: str) -> FileRecord | None:
    """Exact path lookup, then ASCII-case-insensitive fallback for Windows."""
    found = get_file_by_path(conn, filepath)
    if found is not None:
        return found
    row = conn.execute(
        "SELECT id, " + _FILE_COLUMNS + " FROM files WHERE filepath = ? COLLATE NOCASE LIMIT 1",
        (filepath,),
    ).fetchone()
    return _row_to_file(row) if row else None


def wal_checkpoint(conn: sqlite3.Connection, mode: str = "PASSIVE") -> None:
    """Keep the WAL file from growing without blocking readers."""
    if mode not in {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}:
        mode = "PASSIVE"
    try:
        conn.execute(f"PRAGMA wal_checkpoint({mode})")
    except sqlite3.OperationalError:
        logger.debug("wal_checkpoint(%s) failed", mode, exc_info=True)


def touch_file_seen(
    conn: sqlite3.Connection, file_id: int, scan_id: int, scan_root_id: int
) -> None:
    conn.execute(
        "UPDATE files SET last_seen_scan = ?, scan_root_id = ? WHERE id = ?",
        (scan_id, scan_root_id, file_id),
    )


def touch_files_seen_batch(
    conn: sqlite3.Connection,
    file_ids: Sequence[int],
    scan_id: int,
    scan_root_id: int,
) -> None:
    """Mark many files seen in one executemany (write coalescing)."""
    if not file_ids:
        return
    conn.executemany(
        "UPDATE files SET last_seen_scan = ?, scan_root_id = ? WHERE id = ?",
        [(scan_id, scan_root_id, int(fid)) for fid in file_ids],
    )


def insert_file(conn: sqlite3.Connection, record: FileRecord) -> int:
    cur = conn.execute(
        f"INSERT INTO files ({_FILE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            record.filename,
            record.filepath,
            record.parent_path,
            record.extension,
            record.document_type,
            record.modified_time,
            record.file_size,
            record.content,
            record.content_indexed,
            record.index_error,
            record.scan_root_id,
            record.last_seen_scan,
            record.indexed_at,
        ),
    )
    return int(cur.lastrowid)


def update_file(conn: sqlite3.Connection, record: FileRecord) -> None:
    assert record.id is not None
    conn.execute(
        """
        UPDATE files SET
            filename = ?, parent_path = ?, extension = ?, document_type = ?,
            modified_time = ?, file_size = ?, content = ?, content_indexed = ?,
            index_error = ?, scan_root_id = ?, last_seen_scan = ?, indexed_at = ?
        WHERE id = ?
        """,
        (
            record.filename,
            record.parent_path,
            record.extension,
            record.document_type,
            record.modified_time,
            record.file_size,
            record.content,
            record.content_indexed,
            record.index_error,
            record.scan_root_id,
            record.last_seen_scan,
            record.indexed_at,
            record.id,
        ),
    )


def delete_missing_for_root(
    conn: sqlite3.Connection, scan_root_id: int, scan_id: int
) -> int:
    cur = conn.execute(
        "DELETE FROM files WHERE scan_root_id = ? AND last_seen_scan <> ?",
        (scan_root_id, scan_id),
    )
    return cur.rowcount


def clear_files_for_root(conn: sqlite3.Connection, scan_root_id: int) -> int:
    """Remove indexed rows for one root. Other roots stay intact."""
    cur = conn.execute("DELETE FROM files WHERE scan_root_id = ?", (scan_root_id,))
    return int(cur.rowcount or 0)


def clear_all_files(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM files")
    try:
        conn.execute("INSERT INTO files_fts(files_fts) VALUES('rebuild')")
    except sqlite3.OperationalError:
        logger.warning("FTS rebuild after clear failed", exc_info=True)


def rebuild_fts(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO files_fts(files_fts) VALUES('rebuild')")


def vacuum_db(conn: sqlite3.Connection) -> None:
    conn.execute("VACUUM")


def integrity_check(conn: sqlite3.Connection) -> str:
    row = conn.execute("PRAGMA integrity_check").fetchone()
    return str(row[0]) if row else "unknown"


def get_db_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    # Prefer cached per-root totals — full COUNT(*) on 1M+ rows freezes the UI on HDD.
    root_total = conn.execute(
        "SELECT COALESCE(SUM(file_count), 0) FROM scan_roots WHERE enabled = 1"
    ).fetchone()[0]
    if int(root_total or 0) > 0:
        total = int(root_total)
    else:
        total = int(conn.execute("SELECT COUNT(*) FROM files").fetchone()[0])

    cached_content = get_meta(conn, "stats_content_indexed_count")
    if cached_content is not None and str(cached_content).isdigit():
        content_idx = int(cached_content)
    else:
        content_idx = int(
            conn.execute(
                "SELECT COUNT(*) FROM files WHERE content_indexed = 1"
            ).fetchone()[0]
        )
        set_meta(conn, "stats_content_indexed_count", str(content_idx))

    last_scan = get_meta(conn, "last_successful_scan")
    return {
        "file_count": int(total),
        "content_indexed_count": int(content_idx),
        "last_successful_scan": last_scan,
    }


def _row_to_scan_root(row: sqlite3.Row) -> ScanRoot:
    return ScanRoot(
        id=row["id"],
        path=row["path"],
        enabled=bool(row["enabled"]),
        created_at=row["created_at"] or 0,
        last_scan_started=row["last_scan_started"],
        last_scan_completed=row["last_scan_completed"],
        last_scan_id=row["last_scan_id"],
        file_count=row["file_count"] or 0,
        error_count=row["error_count"] or 0,
    )


def _row_to_file(row: sqlite3.Row) -> FileRecord:
    return FileRecord(
        id=row["id"],
        filename=row["filename"],
        filepath=row["filepath"],
        parent_path=row["parent_path"] or "",
        extension=row["extension"] or "",
        document_type=row["document_type"] or "other",
        modified_time=row["modified_time"] or 0,
        file_size=row["file_size"] or 0,
        content=row["content"] or "",
        content_indexed=row["content_indexed"] or 0,
        index_error=row["index_error"],
        scan_root_id=row["scan_root_id"],
        last_seen_scan=row["last_seen_scan"],
        indexed_at=row["indexed_at"],
    )


def execute_retry(
    conn: sqlite3.Connection,
    sql: str,
    params: Sequence[Any] = (),
    *,
    retries: int = 8,
) -> sqlite3.Cursor:
    """Execute with retry on transient 'database is locked'."""
    delay = 0.05
    for attempt in range(retries):
        try:
            return conn.execute(sql, params)
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "locked" in msg or "busy" in msg:
                if attempt == retries - 1:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 1.0)
            else:
                raise
    raise RuntimeError("unreachable")
