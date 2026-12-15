"""Concurrent GUI-read / indexer-write smoke test."""

from __future__ import annotations

import threading
from pathlib import Path

from app.core import database as db
from app.core.config import AppConfig
from app.core.models import SearchMode
from app.core.search_engine import SearchEngine
from app.indexer.indexer import Indexer


def test_search_during_index(app_config: AppConfig, sample_docs: Path) -> None:
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(sample_docs))

    errors: list[BaseException] = []

    def writer() -> None:
        try:
            Indexer(app_config).run()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(20):
                with db.db_connection(app_config.resolved_database_path()) as conn:
                    engine = SearchEngine(conn)
                    engine.search("договір", mode=SearchMode.EVERYWHERE, limit=10)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=writer)
    t2 = threading.Thread(target=reader)
    t1.start()
    t2.start()
    t1.join(timeout=120)
    t2.join(timeout=120)
    assert not errors, errors
