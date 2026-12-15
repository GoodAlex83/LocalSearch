"""Domain models for LocalSearch."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class DocumentType(str, Enum):
    WORD = "word"
    EXCEL = "excel"
    POWERPOINT = "powerpoint"
    PDF = "pdf"
    TEXT = "text"
    HTML = "html"
    RTF = "rtf"
    FOLDER = "folder"
    OTHER = "other"


class SearchMode(str, Enum):
    EVERYWHERE = "everywhere"
    FILENAME = "filename"
    CONTENT = "content"


class ContentIndexStatus(int, Enum):
    NOT_INDEXED = 0
    INDEXED = 1
    SKIPPED_SIZE = 2
    SKIPPED_FORMAT = 3
    ERROR = 4
    EMPTY = 5


EXTENSION_TO_TYPE: dict[str, DocumentType] = {
    ".docx": DocumentType.WORD,
    ".docm": DocumentType.WORD,
    ".doc": DocumentType.WORD,
    ".odt": DocumentType.WORD,
    ".xlsx": DocumentType.EXCEL,
    ".xlsm": DocumentType.EXCEL,
    ".xls": DocumentType.EXCEL,
    ".ods": DocumentType.EXCEL,
    ".pptx": DocumentType.POWERPOINT,
    ".pptm": DocumentType.POWERPOINT,
    ".ppt": DocumentType.POWERPOINT,
    ".odp": DocumentType.POWERPOINT,
    ".pdf": DocumentType.PDF,
    ".txt": DocumentType.TEXT,
    ".csv": DocumentType.TEXT,
    ".md": DocumentType.TEXT,
    ".log": DocumentType.TEXT,
    ".json": DocumentType.TEXT,
    ".xml": DocumentType.TEXT,
    ".ini": DocumentType.TEXT,
    ".yaml": DocumentType.TEXT,
    ".yml": DocumentType.TEXT,
    ".sql": DocumentType.TEXT,
    ".bat": DocumentType.TEXT,
    ".ps1": DocumentType.TEXT,
    ".eml": DocumentType.TEXT,
    ".html": DocumentType.HTML,
    ".htm": DocumentType.HTML,
    ".rtf": DocumentType.RTF,
}

CONTENT_EXTENSIONS = frozenset(
    {
        ".docx",
        ".docm",
        ".odt",
        ".xlsx",
        ".xlsm",
        ".ods",
        ".pptx",
        ".pptm",
        ".odp",
        ".pdf",
        ".txt",
        ".csv",
        ".md",
        ".log",
        ".json",
        ".xml",
        ".ini",
        ".yaml",
        ".yml",
        ".sql",
        ".bat",
        ".ps1",
        ".eml",
        ".html",
        ".htm",
        ".rtf",
    }
)


def document_type_for_extension(ext: str) -> DocumentType:
    return EXTENSION_TO_TYPE.get(ext.lower(), DocumentType.OTHER)


@dataclass
class ParserResult:
    text: str = ""
    success: bool = True
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ScanRoot:
    id: int | None
    path: str
    enabled: bool = True
    created_at: int = 0
    last_scan_started: int | None = None
    last_scan_completed: int | None = None
    last_scan_id: int | None = None
    file_count: int = 0
    error_count: int = 0


@dataclass
class FileRecord:
    id: int | None
    filename: str
    filepath: str
    parent_path: str
    extension: str
    document_type: str
    modified_time: int
    file_size: int
    content: str = ""
    content_indexed: int = 0
    index_error: str | None = None
    scan_root_id: int | None = None
    last_seen_scan: int | None = None
    indexed_at: int | None = None


@dataclass
class SearchResult:
    id: int
    filename: str
    filepath: str
    parent_path: str
    extension: str
    document_type: str
    modified_time: int
    file_size: int
    snippet: str = ""
    rank: float = 0.0


@dataclass
class ScanStats:
    files_scanned: int = 0
    new: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0
    parse_errors: int = 0
    permission_errors: int = 0
    skipped: int = 0
