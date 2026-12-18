"""Concurrent GUI-read / indexer-write smoke test."""

from __future__ import annotations

import threading
from pathlib import Path

from app.core import database as db
from app.core.config import AppConfig
from app.core.models import SearchMode
from app.core.search_engine import SearchEngine
from app.indexer.indexer import Indexer
from app.indexer.mft_service import ack_queue, append_queue, peek_queue


def test_queue_stays_until_ack(tmp_path: Path, monkeypatch) -> None:
    queue = tmp_path / "usn_queue.jsonl"
    monkeypatch.setattr("app.indexer.mft_service.queue_path", lambda: queue)
    append_queue([{"path": r"D:\a.txt"}, {"path": r"D:\b.txt"}])
    first, count = peek_queue(max_items=1)
    assert len(first) == 1
    assert count == 1
    again, _ = peek_queue(max_items=10)
    assert len(again) == 2
    ack_queue(count)
    left, left_count = peek_queue(max_items=10)
    assert [ev["path"] for ev in left] == [r"D:\b.txt"]
    assert left_count == 1


def test_busy_indexer_keeps_queue_events(tmp_path: Path, monkeypatch) -> None:
    """When the lock is held, events must remain for the next poll."""
    queue = tmp_path / "usn_queue.jsonl"
    monkeypatch.setattr("app.indexer.mft_service.queue_path", lambda: queue)
    append_queue([{"path": r"D:\busy.txt", "op": "upsert"}])
    events, count = peek_queue(1)
    assert events and count == 1
    # Simulate the agent giving up because the indexer lock is busy.
    remaining, remaining_count = peek_queue(10)
    assert remaining_count == 1
    assert remaining[0]["path"] == r"D:\busy.txt"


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
