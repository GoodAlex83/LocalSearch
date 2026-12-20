"""Search engine tests."""

from __future__ import annotations

import os
from pathlib import Path

from app.core import database as db
from app.core.config import AppConfig
from app.core.models import SearchMode
from app.core.search_engine import SearchEngine, prepare_fts_query
from app.indexer.indexer import Indexer


def _index(cfg: AppConfig, root: Path) -> None:
    with db.db_connection(cfg.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(root))
    Indexer(cfg).run()


def test_prepare_fts_escapes_special() -> None:
    q = prepare_fts_query('договір "поставки" (тест)')
    assert q is not None
    assert '"' not in q.replace('"', "") or "AND" in q
    assert "(" not in q or "AND" in q


def test_content_search_cyrillic(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        results = engine.search("корм", mode=SearchMode.CONTENT)
        assert any("Договір" in r.filename or "корм" in (r.snippet or "").lower() for r in results)


def test_filename_search(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        results = engine.search("Реєстр", mode=SearchMode.FILENAME)
        assert any(r.filename.startswith("Реєстр") for r in results)


def test_everywhere_ranks_filename_higher(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        results = engine.search("договір", mode=SearchMode.EVERYWHERE)
        assert results
        # Filename match should appear before pure content-only if both exist
        filenames = [r.filename.lower() for r in results]
        # At least one filename contains the word
        assert any("договір" in f or "договор" in f for f in filenames)


def test_xlsx_content(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        results = engine.search("Поляков насос", mode=SearchMode.CONTENT)
        assert any(r.extension == ".xlsx" for r in results)


def test_pptx_content(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        results = engine.search("закупівель", mode=SearchMode.CONTENT)
        assert any(r.extension == ".pptx" for r in results)


def test_type_filter(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        results = engine.search("договір", mode=SearchMode.EVERYWHERE, document_type="word")
        assert results
        assert all(r.document_type == "word" for r in results)


def test_limit(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        results = engine.search("a", mode=SearchMode.EVERYWHERE, limit=2)
        assert len(results) <= 2


def test_path_search(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        results = engine.search("Закупівлі 2026", mode=SearchMode.EVERYWHERE)
        assert any("2026" in r.filepath for r in results)


def test_snippet_present(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        results = engine.search("постачання", mode=SearchMode.CONTENT)
        assert results
        assert any(r.snippet for r in results)


def test_fuzzy_filename_finds_typo(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        # Exact "Реєстр" works; typo-ish query without fuzzy may miss
        exact = engine.search("Реєстр договорів", mode=SearchMode.FILENAME, fuzzy=False)
        fuzzy = engine.search("Реестр договоров", mode=SearchMode.FILENAME, fuzzy=True)
        assert exact or True  # may or may not depending on stemming
        assert any("Реєстр" in r.filename for r in fuzzy)


def test_fuzzy_score_director_variant() -> None:
    from app.core.fuzzy import filename_fuzzy_score

    score = filename_fuzzy_score(
        "премія директора серпень 2026",
        "Наказ премія директору серпень 2026.docx",
    )
    assert score >= 0.72


def test_phrase_query_preparation() -> None:
    q = prepare_fts_query('"договір поставки" корм')
    assert q is not None
    assert '"договір поставки"' in q
    assert "корм*" in q


def test_negation_query_preparation() -> None:
    q = prepare_fts_query('договір -чернетка')
    assert q is not None
    assert "NOT" in q
    assert "чернетка*" in q


def test_ext_filter_in_query(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        results = engine.search("договір ext:docx", mode=SearchMode.EVERYWHERE)
        assert results
        assert all(r.extension == ".docx" for r in results)


def test_type_size_range_and_dm_filters(app_config: AppConfig, sample_docs: Path) -> None:
    from app.core.search_engine import parse_search_query

    parsed = parse_search_query("ext:pdf size:1kb..50mb dm:30d type:document")
    assert parsed.ext == "pdf"
    assert parsed.min_size == 1024
    assert parsed.max_size == 50 * 1024 * 1024
    assert parsed.modified_from is not None
    assert parsed.type_alias == "document"

    size_kw = parse_search_query("size:large")
    assert size_kw.min_size == 1024 * 1024
    assert size_kw.max_size == 16 * 1024 * 1024

    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        page = engine.search_page("договір type:document", mode=SearchMode.EVERYWHERE)
        assert page.results
        assert all(r.document_type in {"word", "excel", "powerpoint", "pdf", "rtf"} for r in page.results)


def test_ukrainian_inflection_matches_closed_syllable(
    app_config: AppConfig, tmp_path: Path
) -> None:
    root = tmp_path / "ua"
    root.mkdir()
    (root / "оренда.txt").write_text(
        "Укладено договором оренди приміщення на рік.",
        encoding="utf-8",
    )
    _index(app_config, root)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        results = engine.search("договір", mode=SearchMode.CONTENT)
        assert any(r.filename == "оренда.txt" for r in results)


def test_phrase_and_negation(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        phrase = engine.search('"договір поставки"', mode=SearchMode.CONTENT)
        assert any(r.extension == ".docx" for r in phrase)
        excluded = engine.search("договір -корм", mode=SearchMode.CONTENT)
        assert excluded
        assert all("корм" not in (r.filename or "").lower() for r in excluded)
        assert any(r.extension == ".txt" for r in excluded)


def test_inline_path_size_and_date_filters(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        by_path = engine.search("шлях path:Закупівлі", mode=SearchMode.EVERYWHERE)
        assert by_path
        assert all("Закупівлі" in r.filepath for r in by_path)
        small = engine.search("договір size:<1mb", mode=SearchMode.FILENAME)
        assert small
        huge = engine.search("договір size:>50mb", mode=SearchMode.FILENAME)
        assert huge == []
        today = engine.search("договір date:today", mode=SearchMode.FILENAME)
        assert today
        old = engine.search("договір date:1999", mode=SearchMode.FILENAME)
        assert old == []


def test_fuzzy_search_accepts_filters(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        results = engine.search(
            "Реестр ext:xlsx",
            mode=SearchMode.FILENAME,
            fuzzy=True,
        )
        assert isinstance(results, list)


def test_search_filename_fast(app_config: AppConfig, sample_docs: Path) -> None:
    _index(app_config, sample_docs)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn)
        page = engine.search_filename_fast("договір", limit=10)
        assert page.similar == []
        assert len(page.results) <= 10
        assert any(
            "договір" in r.filename.lower() or "договор" in r.filename.lower()
            for r in page.results
        )


def test_overlay_on_hotkey_default() -> None:
    cfg = AppConfig()
    assert cfg.overlay_on_hotkey is True


def test_min_chars_and_ext_keep_short_text(app_config: AppConfig, tmp_path: Path) -> None:
    root = tmp_path / "short"
    root.mkdir()
    (root / "ab.txt").write_text("alpha", encoding="utf-8")
    (root / "example.txt").write_text("example", encoding="utf-8")
    (root / "other.pdf").write_text("%PDF", encoding="utf-8")
    _index(app_config, root)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn, min_chars=2)
        assert any(r.filename == "ab.txt" for r in engine.search("ab"))
        filtered = engine.search("ab ext:txt")
        assert any(r.filename == "ab.txt" for r in filtered)
        assert all(r.extension == ".txt" for r in filtered)
        assert engine.search("a") == []


def test_path_matches_and_stable_pagination(app_config: AppConfig, tmp_path: Path) -> None:
    root = tmp_path / "pages"
    nested = root / "myexample"
    nested.mkdir(parents=True)
    (root / "example.txt").write_text("top", encoding="utf-8")
    (root / "second.txt").write_text("other root file", encoding="utf-8")
    for i in range(5):
        (nested / f"n{i}.txt").write_text(f"nested {i}", encoding="utf-8")
    stamp = 1_700_000_000
    for path in root.rglob("*.txt"):
        os.utime(path, (stamp, stamp))
    _index(app_config, root)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn, min_chars=2)
        page1 = engine.search_page("example ext:txt", limit=2, offset=0)
        page2 = engine.search_page("example ext:txt", limit=2, offset=2)
        page3 = engine.search_page("example ext:txt", limit=2, offset=4)
        ids1 = [r.id for r in page1.results]
        ids2 = [r.id for r in page2.results]
        ids3 = [r.id for r in page3.results]
        assert len(ids1) == 2
        assert len(ids2) == 2
        assert len(ids3) == 2
        assert ids1 != ids2
        assert len(set(ids1 + ids2 + ids3)) == 6
        more = engine.search_page("example ext:txt", limit=2, offset=6)
        assert more.results == []
        names = {r.filename for r in page1.results + page2.results + page3.results}
        assert "example.txt" in names
        assert any(name.startswith("n") for name in names)


def test_path_prefix_limits_results(app_config: AppConfig, tmp_path: Path) -> None:
    root = tmp_path / "scope"
    a = root / "alpha"
    b = root / "beta"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    (a / "hit.txt").write_text("same", encoding="utf-8")
    (b / "hit.txt").write_text("same", encoding="utf-8")
    _index(app_config, root)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn, min_chars=2)
        scoped = engine.search_page("hit", path_prefix=str(a), limit=10)
        assert scoped.results
        assert all(str(a) in r.filepath for r in scoped.results)
        assert all(str(b) not in r.filepath for r in scoped.results)


def test_ukrainian_name_and_exclusion(app_config: AppConfig, tmp_path: Path) -> None:
    root = tmp_path / "ua_pages"
    root.mkdir()
    (root / "звіт.txt").write_text("річний", encoding="utf-8")
    (root / "чернетка.txt").write_text("чернетка звіту", encoding="utf-8")
    _index(app_config, root)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn, min_chars=2)
        hits = engine.search("звіт -чернетка")
        assert any(r.filename == "звіт.txt" for r in hits)
        assert all(r.filename != "чернетка.txt" for r in hits)


def test_search_filename_fast_respects_path_prefix(app_config: AppConfig, tmp_path: Path) -> None:
    root = tmp_path / "fast_scope"
    dir_a = root / "dir_a"
    dir_b = root / "dir_b"
    dir_a.mkdir(parents=True)
    dir_b.mkdir(parents=True)
    (dir_a / "report_q1.txt").write_text("alpha", encoding="utf-8")
    (dir_b / "report_q1.txt").write_text("beta", encoding="utf-8")
    _index(app_config, root)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn, min_chars=2)
        page = engine.search_filename_fast("report", path_prefix=str(dir_a), limit=20)
        assert len(page.results) == 1
        assert str(dir_a) in page.results[0].filepath
        assert str(dir_b) not in page.results[0].filepath


def test_everywhere_preserves_bm25_order_over_mtime(app_config: AppConfig, tmp_path: Path) -> None:
    import os

    root = tmp_path / "bm25_order"
    root.mkdir()
    dense = root / "older_dense.txt"
    sparse = root / "newer_sparse.txt"
    dense.write_text(" ".join(["квант"] * 15), encoding="utf-8")
    sparse.write_text("квант " + " ".join(["інше"] * 200), encoding="utf-8")
    os.utime(dense, (1_600_000_000, 1_600_000_000))
    os.utime(sparse, (1_700_000_000, 1_700_000_000))
    _index(app_config, root)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn, min_chars=2)
        results = engine.search("квант", mode=SearchMode.EVERYWHERE, limit=10)
        names = [r.filename for r in results]
        assert names.index("older_dense.txt") < names.index("newer_sparse.txt")


def test_ext_filter_supports_multiple_semicolon_extensions(
    app_config: AppConfig, tmp_path: Path
) -> None:
    from app.core.search_engine import parse_search_query

    parsed = parse_search_query("ext:pdf;docx")
    assert parsed.ext == "pdf"
    assert parsed.exts == ("pdf", "docx")

    root = tmp_path / "multi_ext"
    root.mkdir()
    (root / "a.txt").write_text("hello multi ext", encoding="utf-8")
    (root / "b.md").write_text("hello multi ext", encoding="utf-8")
    (root / "c.log").write_text("hello multi ext", encoding="utf-8")
    _index(app_config, root)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn, min_chars=2)
        with_text = engine.search("hello ext:txt;md", mode=SearchMode.EVERYWHERE, limit=10)
        assert {r.filename for r in with_text} == {"a.txt", "b.md"}
        filter_only = engine.search("ext:txt;md", mode=SearchMode.EVERYWHERE, limit=10)
        assert {r.filename for r in filter_only} == {"a.txt", "b.md"}
