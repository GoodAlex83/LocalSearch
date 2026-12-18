"""Small measurable search run kept fast for CI."""

from __future__ import annotations

import time
from pathlib import Path

from app.core import database as db
from app.core.config import AppConfig
from app.core.models import SearchMode
from app.core.search_engine import SearchEngine
from app.indexer.indexer import Indexer


def test_search_latency_on_small_synthetic_index(app_config: AppConfig, tmp_path: Path) -> None:
    root = tmp_path / "bench"
    root.mkdir()
    for i in range(300):
        (root / f"doc-{i}.txt").write_text(f"договір {i}", encoding="utf-8")
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(root))
    Indexer(app_config).run()
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        engine = SearchEngine(conn, min_chars=2)
        start = time.perf_counter()
        page = engine.search_page("договір", mode=SearchMode.EVERYWHERE, limit=20)
        elapsed_ms = (time.perf_counter() - start) * 1000
        assert page.results
        assert elapsed_ms < 2000
