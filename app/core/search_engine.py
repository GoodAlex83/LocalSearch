"""SQLite FTS5 search engine — no filesystem scanning during queries."""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.core.models import DocumentType, SearchMode, SearchResult

logger = logging.getLogger(__name__)

_QUOTED_RE = re.compile(r'"([^"]*)"')
_FILTER_RE = re.compile(
    r'(?P<key>ext|path|size|date|dm|type):(?P<val>"[^"]+"|\S+)',
    re.IGNORECASE,
)
_PLACEHOLDER_RE = re.compile(r"\x00(\d+)\x00")
_SIZE_RE = re.compile(
    r"^(?P<op>>=|<=|>|<)?(?P<num>\d+(?:[.,]\d+)?)(?P<unit>bytes|byte|kb|mb|gb|tb|b)?$",
    re.IGNORECASE,
)
_SIZE_RANGE_RE = re.compile(
    r"^(?P<a>\d+(?:[.,]\d+)?)(?P<ua>bytes|byte|kb|mb|gb|tb|b)?"
    r"\.\."
    r"(?P<b>\d+(?:[.,]\d+)?)(?P<ub>bytes|byte|kb|mb|gb|tb|b)?$",
    re.IGNORECASE,
)
_RELATIVE_DM_RE = re.compile(r"^(\d+)\s*([hdw])$", re.IGNORECASE)
_FTS_UNSAFE = re.compile(r'[*^:(){}[\]~]')
_WHITESPACE = re.compile(r"\s+")
_UA_ENDINGS = (
    "ові",
    "еві",
    "єві",
    "ами",
    "ями",
    "ах",
    "ях",
    "ам",
    "ям",
    "ою",
    "ею",
    "єю",
    "ів",
    "ом",
    "ем",
    "єм",
    "ій",
    "ий",
    "а",
    "я",
    "у",
    "ю",
    "и",
    "і",
    "е",
    "о",
    "є",
)
_UA_VOWEL_TAIL = re.compile(r"([іое])([^аеиіоуяюєї]{1,3})$")

_SIZE_MULT = {
    "b": 1,
    "byte": 1,
    "bytes": 1,
    "kb": 1024,
    "mb": 1024**2,
    "gb": 1024**3,
    "tb": 1024**4,
}

_SIZE_KEYWORDS: dict[str, tuple[int | None, int | None]] = {
    "empty": (None, 0),
    "tiny": (1, 10 * 1024),
    "small": (10 * 1024, 100 * 1024),
    "medium": (100 * 1024, 1024 * 1024),
    "large": (1024 * 1024, 16 * 1024 * 1024),
    "huge": (16 * 1024 * 1024, 128 * 1024 * 1024),
    "gigantic": (128 * 1024 * 1024, None),
}

DOCUMENT_TYPE_FILTERS: dict[str, tuple[str, ...]] = {
    "all": (),
    "word": (DocumentType.WORD.value,),
    "excel": (DocumentType.EXCEL.value,),
    "powerpoint": (DocumentType.POWERPOINT.value,),
    "pdf": (DocumentType.PDF.value,),
    "text": (DocumentType.TEXT.value, DocumentType.HTML.value, DocumentType.RTF.value),
    "other": (DocumentType.OTHER.value, DocumentType.FOLDER.value),
}

TYPE_ALIAS_FILTERS: dict[str, tuple[str, ...]] = {
    "document": (
        DocumentType.WORD.value,
        DocumentType.EXCEL.value,
        DocumentType.POWERPOINT.value,
        DocumentType.PDF.value,
        DocumentType.RTF.value,
    ),
    "doc": (
        DocumentType.WORD.value,
        DocumentType.EXCEL.value,
        DocumentType.POWERPOINT.value,
        DocumentType.PDF.value,
        DocumentType.RTF.value,
    ),
    "image": (DocumentType.OTHER.value,),
    "code": (DocumentType.TEXT.value,),
    "folder": (DocumentType.FOLDER.value,),
    **{k: v for k, v in DOCUMENT_TYPE_FILTERS.items() if k != "all" and v},
}

_IMAGE_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".bmp",
    ".webp",
    ".ico",
    ".tif",
    ".tiff",
    ".svg",
}
_CODE_EXTS = {
    ".py",
    ".js",
    ".ts",
    ".json",
    ".xml",
    ".yaml",
    ".yml",
    ".ini",
    ".sql",
    ".bat",
    ".ps1",
    ".css",
    ".html",
    ".htm",
}


@dataclass(frozen=True)
class ParsedQuery:
    """User text plus inline filters (ext:, path:, size:, date/dm:, type:)."""

    text: str
    ext: str | None = None
    exts: tuple[str, ...] = ()
    path_contains: str | None = None
    min_size: int | None = None
    max_size: int | None = None
    modified_from: int | None = None
    modified_to: int | None = None
    type_alias: str | None = None


@dataclass
class SearchPage:
    results: list[SearchResult]
    similar: list[SearchResult]


def _parse_size_bytes(num: str, unit: str | None) -> int:
    value = float(num.replace(",", "."))
    mult = _SIZE_MULT[(unit or "b").lower()]
    return int(value * mult)


def _parse_size_token(token: str) -> tuple[str, int | None, int | None]:
    """Return (op, min_size, max_size) — op used only for single-bound compares."""
    raw = token.strip().lower()
    if raw in _SIZE_KEYWORDS:
        lo, hi = _SIZE_KEYWORDS[raw]
        return "", lo, hi
    range_match = _SIZE_RANGE_RE.match(raw)
    if range_match:
        a = _parse_size_bytes(range_match.group("a"), range_match.group("ua"))
        b = _parse_size_bytes(range_match.group("b"), range_match.group("ub"))
        return "", min(a, b), max(a, b)
    match = _SIZE_RE.match(raw)
    if not match:
        return "", None, None
    op = match.group("op") or ">="
    nbytes = _parse_size_bytes(match.group("num"), match.group("unit"))
    if op == ">":
        return op, nbytes + 1, None
    if op == ">=":
        return op, nbytes, None
    if op == "<":
        return op, None, max(0, nbytes - 1)
    if op == "<=":
        return op, None, nbytes
    return op, nbytes, None


def _parse_date_span(token: str) -> tuple[int, int] | None:
    raw = token.strip().lower()
    now = datetime.now()
    if raw in {"today", "сьогодні"}:
        start = datetime(now.year, now.month, now.day)
        end = start + timedelta(days=1)
    elif raw in {"yesterday", "вчора"}:
        end = datetime(now.year, now.month, now.day)
        start = end - timedelta(days=1)
    elif raw in {"week", "thisweek", "7d"}:
        end = now + timedelta(days=1)
        start = now - timedelta(days=7)
    elif raw in {"month", "thismonth", "30d"}:
        end = now + timedelta(days=1)
        start = now - timedelta(days=30)
    else:
        rel = _RELATIVE_DM_RE.match(raw)
        if rel:
            amount = int(rel.group(1))
            unit = rel.group(2).lower()
            delta = {
                "h": timedelta(hours=amount),
                "d": timedelta(days=amount),
                "w": timedelta(weeks=amount),
            }[unit]
            end = now + timedelta(seconds=1)
            start = now - delta
        elif re.fullmatch(r"\d{4}", raw):
            year = int(raw)
            start = datetime(year, 1, 1)
            end = datetime(year + 1, 1, 1)
        elif re.fullmatch(r"\d{4}-\d{2}", raw):
            year, month = int(raw[:4]), int(raw[5:7])
            if not 1 <= month <= 12:
                return None
            start = datetime(year, month, 1)
            end = datetime(year + 1, 1, 1) if month == 12 else datetime(year, month + 1, 1)
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            try:
                start = datetime(int(raw[:4]), int(raw[5:7]), int(raw[8:10]))
            except ValueError:
                return None
            end = start + timedelta(days=1)
        else:
            return None
    return int(start.timestamp()), int(end.timestamp())


def parse_search_query(raw: str) -> ParsedQuery:
    """Split a search line into FTS text and inline filters.

    Quoted phrases are preserved, so `path:` inside quotes stays literal text.
    """
    text = raw or ""
    held: list[str] = []

    def _hold(match: re.Match[str]) -> str:
        held.append(match.group(0))
        return f"\x00{len(held) - 1}\x00"

    protected = _QUOTED_RE.sub(_hold, text)
    ext: str | None = None
    exts: tuple[str, ...] = ()
    path_contains: str | None = None
    min_size: int | None = None
    max_size: int | None = None
    modified_from: int | None = None
    modified_to: int | None = None
    type_alias: str | None = None

    def _apply(match: re.Match[str]) -> str:
        nonlocal ext, exts, path_contains, min_size, max_size, modified_from, modified_to, type_alias
        key = match.group("key").lower()
        value = match.group("val").strip()
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            value = value[1:-1]
        if not value:
            return " "
        if key == "ext":
            parts = [
                p.strip().lower().lstrip(".")
                for p in value.split(";")
                if p.strip().lstrip(".")
            ]
            if parts:
                exts = tuple(dict.fromkeys(parts))
                ext = exts[0]
        elif key == "path":
            path_contains = value
        elif key == "size":
            _op, lo, hi = _parse_size_token(value)
            if lo is None and hi is None:
                return match.group(0)
            if lo is not None:
                min_size = lo
            if hi is not None:
                max_size = hi
        elif key in {"date", "dm"}:
            span = _parse_date_span(value)
            if span is None:
                return match.group(0)
            modified_from, modified_to = span
        elif key == "type":
            type_alias = value.lower().split(";")[0]
        return " "

    cleaned = _FILTER_RE.sub(_apply, protected)
    cleaned = _PLACEHOLDER_RE.sub(lambda m: held[int(m.group(1))], cleaned)
    cleaned = _WHITESPACE.sub(" ", cleaned).strip()
    return ParsedQuery(
        text=cleaned,
        ext=ext,
        exts=exts,
        path_contains=path_contains,
        min_size=min_size,
        max_size=max_size,
        modified_from=modified_from,
        modified_to=modified_to,
        type_alias=type_alias,
    )


def query_highlight_terms(raw: str) -> list[str]:
    """Original words the user typed, for snippet and filename highlighting."""
    parsed = parse_search_query(raw)
    text = _QUOTED_RE.sub(lambda m: " " + m.group(1) + " ", parsed.text)
    text = _FTS_UNSAFE.sub(" ", text)
    terms: list[str] = []
    for token in _WHITESPACE.split(text):
        if token.startswith("-"):
            continue
        clean = token.strip('"').strip()
        if len(clean) >= 3 and clean not in terms:
            terms.append(clean)
    return terms[:8]


def _expand_ukrainian_alternation(term: str) -> list[str]:
    """Stem plus і/о/е alternation so «договір» matches «договору»."""
    lower = term.lower()
    variants = [term]
    seen = {lower}
    if len(lower) < 4:
        return variants

    stem = lower
    for ending in _UA_ENDINGS:
        if lower.endswith(ending) and len(lower) - len(ending) >= 4:
            stem = lower[: -len(ending)]
            break

    candidates = {lower, stem}
    for base in (lower, stem):
        match = _UA_VOWEL_TAIL.search(base)
        if not match or match.start(1) < 2:
            continue
        prefix, vowel, tail = base[: match.start(1)], match.group(1), match.group(2)
        swaps = ("о", "е") if vowel == "і" else ("і",)
        for swap in swaps:
            candidates.add(prefix + swap + tail)

    for alt in candidates:
        if len(alt) < 4 or alt in seen:
            continue
        seen.add(alt)
        variants.append(alt)
        if len(variants) >= 4:
            break
    return variants


def prepare_fts_query(raw: str, *, prefix: bool = True) -> str | None:
    """Convert user input into a safe, expressive FTS5 MATCH expression.

    Supports:
    - Exact phrases in quotes: "договір поставки"
    - Negations: -чернетка
    - Root vowel alternation: договір -> (договір* OR договор*)
    - Stripping unsafe punctuation: ()*^:[]~
    """
    text = parse_search_query(raw).text
    if not text:
        return None

    # 1. Extract quoted phrases
    phrases: list[str] = []

    def _save_phrase(m: re.Match[str]) -> str:
        phrase_content = _FTS_UNSAFE.sub(" ", m.group(1)).strip()
        cleaned_words = [w for w in _WHITESPACE.split(phrase_content) if w]
        if cleaned_words:
            safe_phrase = " ".join(cleaned_words)
            phrases.append(f'"{safe_phrase}"')
        return " "

    remaining = _QUOTED_RE.sub(_save_phrase, text)
    cleaned = _FTS_UNSAFE.sub(" ", remaining)
    raw_tokens = [t for t in _WHITESPACE.split(cleaned) if t]

    pos_terms: list[str] = list(phrases)
    neg_terms: list[str] = []

    for tok in raw_tokens:
        is_neg = tok.startswith("-") and len(tok) > 1
        term_clean = tok[1:] if is_neg else tok
        safe = term_clean.replace('"', "").strip()
        if not safe:
            continue
        needs_quote = bool(re.search(r"[^\w]", safe, flags=re.UNICODE))

        alts = (
            _expand_ukrainian_alternation(safe)
            if (not is_neg and not needs_quote)
            else [safe]
        )
        if len(alts) > 1 and prefix:
            expr = "(" + " OR ".join(f"{a}*" for a in alts) + ")"
        elif needs_quote:
            expr = f'"{safe}"*' if prefix else f'"{safe}"'
        else:
            expr = f"{safe}*" if prefix else safe

        if is_neg:
            neg_terms.append(expr)
        else:
            pos_terms.append(expr)

    if not pos_terms:
        return None

    fts = " AND ".join(pos_terms)
    if neg_terms:
        fts = f"({fts}) NOT " + " NOT ".join(neg_terms)
    return fts


def prepare_like_pattern(raw: str) -> str:
    text = (raw or "").strip()
    text = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{text}%"


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _positive_tokens(query: str) -> list[str]:
    text = _QUOTED_RE.sub(lambda m: " " + m.group(1) + " ", query or "")
    text = _FTS_UNSAFE.sub(" ", text)
    tokens: list[str] = []
    for token in _WHITESPACE.split(text):
        if not token or (token.startswith("-") and len(token) > 1):
            continue
        clean = token.strip('"').strip()
        if clean:
            tokens.append(clean)
    return tokens


def _negative_tokens(query: str) -> list[str]:
    text = _FTS_UNSAFE.sub(" ", query or "")
    tokens: list[str] = []
    for token in _WHITESPACE.split(text):
        if token.startswith("-") and len(token) > 1:
            clean = token[1:].strip('"').strip()
            if clean:
                tokens.append(clean)
    return tokens


def _rank_text(query: str) -> str:
    tokens = _positive_tokens(query)
    return " ".join(tokens) if tokens else (query or "")


class SearchEngine:
    """Read-only search against the LocalSearch SQLite index."""

    def __init__(self, conn: sqlite3.Connection, *, min_chars: int = 3) -> None:
        self._conn = conn
        self._min_chars = max(1, int(min_chars))

    def search(
        self,
        query: str,
        *,
        mode: SearchMode = SearchMode.EVERYWHERE,
        document_type: str = "all",
        limit: int = 100,
        offset: int = 0,
        fuzzy: bool = False,
    ) -> list[SearchResult]:
        page = self.search_page(
            query,
            mode=mode,
            document_type=document_type,
            limit=limit,
            offset=offset,
            include_similar=fuzzy,
        )
        if fuzzy and page.similar:
            have = {r.id for r in page.results}
            merged = list(page.results)
            for item in page.similar:
                if item.id not in have and len(merged) < limit:
                    merged.append(item)
            return merged
        return page.results

    def search_filename_fast(
        self,
        query: str,
        *,
        document_type: str = "all",
        limit: int = 20,
        path_prefix: str | None = None,
    ) -> SearchPage:
        """Quick filename-only pass for progressive EVERYWHERE UI (no similar)."""
        return self.search_page(
            query,
            mode=SearchMode.FILENAME,
            document_type=document_type,
            limit=limit,
            offset=0,
            include_similar=False,
            path_prefix=path_prefix,
        )

    def search_page(
        self,
        query: str,
        *,
        mode: SearchMode = SearchMode.EVERYWHERE,
        document_type: str = "all",
        limit: int = 100,
        offset: int = 0,
        include_similar: bool = True,
        min_chars: int | None = None,
        path_prefix: str | None = None,
    ) -> SearchPage:
        from dataclasses import replace

        threshold = self._min_chars if min_chars is None else max(1, int(min_chars))
        parsed = parse_search_query(query)
        query = parsed.text
        if path_prefix and not parsed.path_contains:
            parsed = replace(parsed, path_contains=path_prefix.rstrip("\\/"))
        if parsed.type_alias and document_type == "all":
            document_type = parsed.type_alias
        if parsed.ext and len(parsed.exts) <= 1 and document_type == "all":
            from app.core.models import document_type_for_extension

            inferred = document_type_for_extension("." + parsed.ext).value
            if inferred and inferred != "other":
                document_type = inferred

        has_filters = any(
            [
                parsed.ext,
                parsed.path_contains,
                parsed.min_size is not None,
                parsed.max_size is not None,
                parsed.modified_from is not None,
                parsed.modified_to is not None,
                parsed.type_alias,
                document_type != "all",
            ]
        )
        # Empty text with filters browses by metadata. Short non-empty text still searches.
        if not query and has_filters:
            results = self._filter_only_search(
                parsed=parsed,
                document_type=document_type,
                limit=limit,
                offset=offset,
            )
            results = self._apply_open_recency(results)
            return SearchPage(results=results, similar=[])
        if len(query) < threshold:
            return SearchPage(results=[], similar=[])

        start = time.perf_counter()
        try:
            results = self._search_impl(
                query,
                parsed=parsed,
                mode=mode,
                document_type=document_type,
                limit=limit,
                offset=offset,
            )
        except sqlite3.OperationalError as exc:
            logger.warning("FTS search failed (%s); using LIKE fallback", exc)
            results = self._fallback_like_search(
                query,
                parsed=parsed,
                mode=mode,
                document_type=document_type,
                limit=limit,
                offset=offset,
            )

        results = self._apply_open_recency(results)

        similar: list[SearchResult] = []
        if include_similar and mode != SearchMode.CONTENT and offset == 0:
            similar = self._similar_filename_results(
                query,
                results,
                parsed=parsed,
                document_type=document_type,
                limit=min(12, max(4, limit // 4)),
            )

        elapsed_ms = (time.perf_counter() - start) * 1000
        logger.debug(
            "Search %r mode=%s -> %d + %d similar in %.1fms",
            query,
            mode.value,
            len(results),
            len(similar),
            elapsed_ms,
        )
        return SearchPage(results=results, similar=similar)

    def _filter_only_search(
        self,
        *,
        parsed: ParsedQuery,
        document_type: str,
        limit: int,
        offset: int,
    ) -> list[SearchResult]:
        type_sql, type_params = self._type_clause(document_type, parsed)
        sql = f"""
        SELECT
            f.id, f.filename, f.filepath, f.parent_path, f.extension,
            f.document_type, f.modified_time, f.file_size,
            '' AS snippet,
            4 AS rank_bucket,
            0.0 AS bm25_score
        FROM files f
        WHERE 1=1
        {type_sql}
        ORDER BY f.modified_time DESC, f.id ASC
        LIMIT ? OFFSET ?
        """
        rows = self._conn.execute(sql, [*type_params, limit, offset]).fetchall()
        return [_row_to_result(r) for r in rows]

    def _apply_open_recency(self, results: list[SearchResult]) -> list[SearchResult]:
        if not results:
            return results
        try:
            from app.core import database as db_mod

            counts = db_mod.open_counts(self._conn, [r.id for r in results])
        except Exception:
            return results
        if not counts:
            return results
        for item in results:
            boost = min(1.5, 0.08 * counts.get(item.id, 0))
            item.rank = max(0.0, item.rank - boost)
        results.sort(key=lambda r: (r.rank, -r.modified_time))
        return results

    def _type_clause(
        self, document_type: str, parsed: ParsedQuery | None = None
    ) -> tuple[str, list[object]]:
        parts: list[str] = []
        params: list[object] = []
        parsed = parsed or ParsedQuery(text="")
        ext_list = parsed.exts if parsed.exts else ((parsed.ext,) if parsed.ext else ())
        if ext_list:
            norm_exts = [e if e.startswith(".") else f".{e}" for e in ext_list]
            if len(norm_exts) == 1:
                parts.append("lower(f.extension) = lower(?)")
                params.append(norm_exts[0])
            else:
                placeholders = ",".join("?" * len(norm_exts))
                parts.append(f"lower(f.extension) IN ({placeholders})")
                params.extend(e.lower() for e in norm_exts)

        alias = (parsed.type_alias or "").lower()
        if alias == "image":
            placeholders = ",".join("?" * len(_IMAGE_EXTS))
            parts.append(f"lower(f.extension) IN ({placeholders})")
            params.extend(sorted(_IMAGE_EXTS))
        elif alias == "code":
            placeholders = ",".join("?" * len(_CODE_EXTS))
            parts.append(f"lower(f.extension) IN ({placeholders})")
            params.extend(sorted(_CODE_EXTS))
        else:
            types = TYPE_ALIAS_FILTERS.get(document_type) or DOCUMENT_TYPE_FILTERS.get(
                document_type, ()
            )
            if types:
                placeholders = ",".join("?" * len(types))
                parts.append(f"f.document_type IN ({placeholders})")
                params.extend(types)
        if parsed.path_contains:
            like = prepare_like_pattern(parsed.path_contains)
            parts.append(
                "(f.filepath LIKE ? ESCAPE '\\' OR f.parent_path LIKE ? ESCAPE '\\')"
            )
            params.extend([like, like])
        if parsed.min_size is not None:
            parts.append("COALESCE(f.file_size, 0) >= ?")
            params.append(parsed.min_size)
        if parsed.max_size is not None:
            parts.append("COALESCE(f.file_size, 0) <= ?")
            params.append(parsed.max_size)
        if parsed.modified_from is not None:
            parts.append("COALESCE(f.modified_time, 0) >= ?")
            params.append(parsed.modified_from)
        if parsed.modified_to is not None:
            parts.append("COALESCE(f.modified_time, 0) < ?")
            params.append(parsed.modified_to)
        if not parts:
            return "", []
        return " AND " + " AND ".join(parts), params

    def _search_impl(
        self,
        query: str,
        *,
        parsed: ParsedQuery,
        mode: SearchMode,
        document_type: str,
        limit: int,
        offset: int,
    ) -> list[SearchResult]:
        fts_query = prepare_fts_query(query)
        if not fts_query:
            return []

        type_sql, type_params = self._type_clause(document_type, parsed)
        rank = _rank_text(query)
        like = prepare_like_pattern(rank)
        exact = rank
        prefix_like = _escape_like(rank) + "%"
        q_lower = rank.lower()

        if mode == SearchMode.FILENAME:
            match_col = "files_fts.filename"
            snippet_expr = "''"
        elif mode == SearchMode.CONTENT:
            match_col = "files_fts.content"
            snippet_expr = "snippet(files_fts, 1, '«', '»', '…', 12)"
        else:
            match_col = "files_fts"
            snippet_expr = "snippet(files_fts, 1, '«', '»', '…', 12)"

        sql = f"""
        SELECT
            f.id,
            f.filename,
            f.filepath,
            f.parent_path,
            f.extension,
            f.document_type,
            f.modified_time,
            f.file_size,
            {snippet_expr} AS snippet,
            CASE
                WHEN lower(f.filename) = lower(?) THEN 0
                WHEN lower(f.filename) LIKE lower(?) ESCAPE '\\' THEN 1
                WHEN lower(f.filename) LIKE lower(?) ESCAPE '\\' THEN 2
                WHEN instr(lower(f.filename), ?) > 0 THEN 3
                WHEN instr(lower(f.parent_path), ?) > 0
                     OR instr(lower(f.filepath), ?) > 0 THEN 5
                ELSE 4
            END AS rank_bucket,
            bm25(files_fts) AS bm25_score
        FROM files_fts
        JOIN files f ON f.id = files_fts.rowid
        WHERE {match_col} MATCH ?
        {type_sql}
        ORDER BY rank_bucket ASC, bm25_score ASC, f.modified_time DESC, f.id ASC
        LIMIT ? OFFSET ?
        """

        # EVERYWHERE merges FTS and path hits before paging so path-only matches
        # are not dropped when FTS already filled one page.
        fetch_limit = (offset + limit) if mode == SearchMode.EVERYWHERE else limit
        fetch_offset = 0 if mode == SearchMode.EVERYWHERE else offset

        params: list[object] = [
            exact,
            prefix_like,
            like,
            q_lower,
            q_lower,
            q_lower,
            fts_query,
            *type_params,
            fetch_limit,
            fetch_offset,
        ]

        rows = self._conn.execute(sql, params).fetchall()
        bm25_by_id = {int(r["id"]): float(r["bm25_score"] or 0.0) for r in rows}
        results = [_row_to_result(r) for r in rows]

        if mode == SearchMode.EVERYWHERE:
            path_results = self._path_search(
                query,
                parsed=parsed,
                document_type=document_type,
                limit=fetch_limit,
                exclude_ids={r.id for r in results},
            )
            results = _merge_unique(results, path_results)
            results.sort(
                key=lambda r: (
                    _result_rank_bucket(r, query),
                    bm25_by_id.get(r.id, 0.0),
                    -int(r.modified_time or 0),
                    int(r.id),
                )
            )
            return results[offset : offset + limit]

        return results

    def _path_search(
        self,
        query: str,
        *,
        parsed: ParsedQuery,
        document_type: str,
        limit: int,
        exclude_ids: set[int],
    ) -> list[SearchResult]:
        if limit <= 0:
            return []
        tokens = [t for t in _positive_tokens(query) if len(t) >= 2]
        if not tokens:
            return []

        type_sql, type_params = self._type_clause(document_type, parsed)
        clauses: list[str] = []
        params: list[object] = []
        for tok in tokens:
            like = prepare_like_pattern(tok)
            clauses.append(
                "(f.filepath LIKE ? ESCAPE '\\' OR f.parent_path LIKE ? ESCAPE '\\')"
            )
            params.extend([like, like])

        # SQL order is type_sql then exclude_sql — bind parameters the same way.
        params.extend(type_params)
        exclude_sql = ""
        if exclude_ids:
            placeholders = ",".join("?" * len(exclude_ids))
            exclude_sql = f" AND f.id NOT IN ({placeholders})"
            params.extend(sorted(exclude_ids))

        sql = f"""
        SELECT
            f.id, f.filename, f.filepath, f.parent_path, f.extension,
            f.document_type, f.modified_time, f.file_size,
            '' AS snippet,
            5 AS rank_bucket,
            0.0 AS bm25_score
        FROM files f
        WHERE {' AND '.join(clauses)}
        {type_sql}
        {exclude_sql}
        ORDER BY f.modified_time DESC, f.id ASC
        LIMIT ?
        """
        params.append(limit)
        rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_result(r) for r in rows]

    def _fallback_like_search(
        self,
        query: str,
        *,
        parsed: ParsedQuery,
        mode: SearchMode,
        document_type: str,
        limit: int,
        offset: int,
    ) -> list[SearchResult]:
        tokens = _positive_tokens(query)
        if not tokens:
            return []
        type_sql, type_params = self._type_clause(document_type, parsed)
        clauses: list[str] = []
        where_params: list[object] = []
        for tok in tokens:
            like = prepare_like_pattern(tok)
            if mode == SearchMode.FILENAME:
                clauses.append("f.filename LIKE ? ESCAPE '\\'")
                where_params.append(like)
            elif mode == SearchMode.CONTENT:
                clauses.append("IFNULL(f.content, '') LIKE ? ESCAPE '\\'")
                where_params.append(like)
            else:
                clauses.append(
                    "(f.filename LIKE ? ESCAPE '\\' OR IFNULL(f.content, '') LIKE ? "
                    "ESCAPE '\\' OR f.filepath LIKE ? ESCAPE '\\')"
                )
                where_params.extend([like, like, like])
        for tok in _negative_tokens(query):
            like = prepare_like_pattern(tok)
            clauses.append(
                "IFNULL(f.filename, '') NOT LIKE ? ESCAPE '\\' "
                "AND IFNULL(f.content, '') NOT LIKE ? ESCAPE '\\'"
            )
            where_params.extend([like, like])
        where = " AND ".join(clauses)
        snippet_like = prepare_like_pattern(tokens[0])
        name_like = prepare_like_pattern(tokens[0])

        sql = f"""
        SELECT
            f.id, f.filename, f.filepath, f.parent_path, f.extension,
            f.document_type, f.modified_time, f.file_size,
            CASE
                WHEN f.content LIKE ? ESCAPE '\\' THEN substr(f.content, 1, 160)
                ELSE ''
            END AS snippet,
            CASE WHEN lower(f.filename) LIKE lower(?) ESCAPE '\\' THEN 2 ELSE 4 END
                AS rank_bucket,
            0.0 AS bm25_score
        FROM files f
        WHERE ({where})
        {type_sql}
        ORDER BY rank_bucket ASC, f.modified_time DESC
        LIMIT ? OFFSET ?
        """
        all_params = [snippet_like, name_like, *where_params, *type_params, limit, offset]
        rows = self._conn.execute(sql, all_params).fetchall()
        return [_row_to_result(r) for r in rows]

    def _similar_filename_results(
        self,
        query: str,
        existing: list[SearchResult],
        *,
        parsed: ParsedQuery,
        document_type: str,
        limit: int,
        threshold: float = 0.72,
    ) -> list[SearchResult]:
        """Filename fuzzy matches not already in the primary result set."""
        from app.core.fuzzy import filename_fuzzy_score

        have = {r.id for r in existing}
        type_sql, type_params = self._type_clause(document_type, parsed)
        fuzzy_query = _rank_text(query)

        tokens = [t for t in _positive_tokens(query) if len(t) >= 3]
        params: list[object] = []
        where_extra = ""
        if tokens:
            likes = []
            for tok in tokens[:6]:
                prefix = _escape_like(tok[: max(3, min(len(tok), 4))])
                likes.append("lower(f.filename) LIKE lower(?) ESCAPE '\\'")
                params.append(f"%{prefix}%")
            where_extra = " AND (" + " OR ".join(likes) + ")"

        # Cap candidates so fuzzy scoring stays bounded on large indexes.
        candidate_limit = max(limit * 40, 500)
        sql = f"""
        SELECT
            f.id, f.filename, f.filepath, f.parent_path, f.extension,
            f.document_type, f.modified_time, f.file_size
        FROM files f
        WHERE 1=1
        {type_sql}
        {where_extra}
        ORDER BY f.modified_time DESC, f.id ASC
        LIMIT ?
        """
        rows = self._conn.execute(
            sql, [*type_params, *params, candidate_limit]
        ).fetchall()

        scored: list[tuple[float, SearchResult]] = []
        for row in rows:
            if row["id"] in have:
                continue
            score = filename_fuzzy_score(fuzzy_query, row["filename"] or "")
            if score < threshold:
                continue
            result = SearchResult(
                id=row["id"],
                filename=row["filename"],
                filepath=row["filepath"],
                parent_path=row["parent_path"] or "",
                extension=row["extension"] or "",
                document_type=row["document_type"] or "other",
                modified_time=row["modified_time"] or 0,
                file_size=row["file_size"] or 0,
                snippet=f"≈ схожа назва ({int(score * 100)}%)",
                rank=6.0 + (1.0 - score),
            )
            scored.append((score, result))

        scored.sort(key=lambda x: (-x[0], -x[1].modified_time))
        return [r for _, r in scored[:limit]]

    def _merge_fuzzy_filename_results(
        self,
        query: str,
        existing: list[SearchResult],
        *,
        parsed: ParsedQuery,
        document_type: str,
        limit: int,
        threshold: float = 0.72,
    ) -> list[SearchResult]:
        similar = self._similar_filename_results(
            query,
            existing,
            parsed=parsed,
            document_type=document_type,
            limit=max(0, limit - len(existing)),
            threshold=threshold,
        )
        return (list(existing) + similar)[:limit]


def _merge_unique(
    primary: list[SearchResult], extra: list[SearchResult]
) -> list[SearchResult]:
    seen = {item.id for item in primary}
    out = list(primary)
    for item in extra:
        if item.id in seen:
            continue
        seen.add(item.id)
        out.append(item)
    return out


def _result_rank_bucket(result: SearchResult, query: str) -> int:
    name = (result.filename or "").lower()
    path = f"{result.parent_path}\\{result.filepath}".lower()
    needle = _rank_text(query).lower()
    if not needle:
        return 5
    if name == needle:
        return 0
    if name.startswith(needle):
        return 1
    if needle in name:
        return 3
    if needle in path:
        return 5
    return 4


def _row_to_result(row: sqlite3.Row) -> SearchResult:
    snippet = row["snippet"] or ""
    return SearchResult(
        id=row["id"],
        filename=row["filename"],
        filepath=row["filepath"],
        parent_path=row["parent_path"] or "",
        extension=row["extension"] or "",
        document_type=row["document_type"] or "other",
        modified_time=row["modified_time"] or 0,
        file_size=row["file_size"] or 0,
        snippet=snippet,
        rank=float(row["rank_bucket"]) + float(row["bm25_score"] or 0) * 0.01,
    )
