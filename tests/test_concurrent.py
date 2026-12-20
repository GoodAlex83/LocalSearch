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


def test_queue_concurrent_append_and_ack(tmp_path: Path, monkeypatch) -> None:
    queue = tmp_path / "usn_queue.jsonl"
    monkeypatch.setattr("app.indexer.mft_service.queue_path", lambda: queue)

    total = 200
    expected = [rf"D:\file_{i}.txt" for i in range(total)]
    done = threading.Event()
    errors: list[BaseException] = []
    seen: list[str] = []

    def producer() -> None:
        try:
            for i in range(0, total, 5):
                batch = [{"path": p, "op": "upsert"} for p in expected[i : i + 5]]
                append_queue(batch)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            done.set()

    def consumer() -> None:
        try:
            while True:
                events, count = peek_queue(max_items=7)
                if count == 0:
                    if done.is_set():
                        events, count = peek_queue(max_items=7)
                        if count == 0:
                            break
                    continue
                for ev in events:
                    seen.append(ev["path"])
                ack_queue(count)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=producer)
    t2 = threading.Thread(target=consumer)
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)
    assert not errors, errors
    assert seen == expected
    left, left_count = peek_queue(max_items=10)
    assert left == [] and left_count == 0


def test_queue_overflow_collapses_to_reconcile(tmp_path: Path, monkeypatch) -> None:
    queue = tmp_path / "usn_queue.jsonl"
    monkeypatch.setattr("app.indexer.mft_service.queue_path", lambda: queue)
    monkeypatch.setattr("app.indexer.mft_service.MAX_QUEUE_BYTES", 256)

    for i in range(10):
        append_queue([{"path": rf"D:\very\long\folder\name\item_{i}.txt", "op": "upsert"}])

    assert queue.stat().st_size <= 256
    events, count = peek_queue(max_items=10)
    assert count == 1
    assert len(events) == 1
    assert events[0]["op"] == "reconcile"
    assert events[0]["reason"] == "queue_overflow"


def test_agent_poll_keeps_queue_when_scan_not_started(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    from app.agent.agent import AgentApp

    queue = tmp_path / "usn_queue.jsonl"
    db_path = tmp_path / "test.db"
    cfg = AppConfig(database_path=str(db_path), ntfs_usn_live=True)
    monkeypatch.setattr("app.indexer.mft_service.queue_path", lambda: queue)
    monkeypatch.setattr("app.agent.agent.load_config", lambda: cfg)

    agent = AgentApp.__new__(AgentApp)
    agent.config = cfg
    agent.act_auto = SimpleNamespace(isChecked=lambda: True)
    agent._usn_active = False
    agent._usn_worker_lock = threading.Lock()

    scan_results = iter([False, True, False, True])
    agent.request_scan = lambda *, force=False: next(scan_results)  # type: ignore[method-assign]

    # Case 1: > 200 unique paths
    append_queue([{"path": rf"D:\bulk\f_{i}.txt", "op": "upsert"} for i in range(205)])
    agent._poll_usn_queue()
    events, count = peek_queue(max_items=300)
    assert count == 205
    assert len(events) == 205
    with db.db_connection(db_path, readonly=True) as conn:
        assert db.get_meta(conn, "needs_reconcile") == "1"

    agent._poll_usn_queue()
    events, count = peek_queue(max_items=300)
    assert events == [] and count == 0

    # Reset needs_reconcile for Case 2: single reconcile marker
    with db.db_connection(db_path) as conn:
        db.set_meta(conn, "needs_reconcile", "0")
        conn.commit()

    append_queue([{"op": "reconcile", "reason": "queue_overflow", "ts": 1}])
    agent._poll_usn_queue()
    events, count = peek_queue(max_items=10)
    assert count == 1 and events[0]["op"] == "reconcile"
    with db.db_connection(db_path, readonly=True) as conn:
        assert db.get_meta(conn, "needs_reconcile") == "1"

    agent._poll_usn_queue()
    events, count = peek_queue(max_items=10)
    assert events == [] and count == 0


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


def test_watcher_filters_excluded_and_caps_burst(tmp_path: Path) -> None:
    from app.agent.watcher import DebouncedRootWatcher

    events: list[object] = []
    watcher = DebouncedRootWatcher(
        [str(tmp_path)],
        debounce_seconds=5.0,
        on_change=lambda paths: events.append(paths),
        max_paths=3,
        excluded_directories=["node_modules"],
        excluded_extensions=[".tmp"],
    )
    assert watcher._record_path(str(tmp_path / "node_modules" / "a.txt")) is False
    assert watcher._record_path(str(tmp_path / "foo.tmp")) is False
    assert len(watcher._changed_paths) == 0

    for i in range(5):
        assert watcher._record_path(str(tmp_path / f"doc_{i}.txt")) is True
    assert watcher._overflow is True
    assert len(watcher._changed_paths) == 0

    watcher._pending = True
    watcher._last_event = 0.0
    watcher._fire()
    assert events == [None]
    assert watcher._overflow is False


def test_is_pid_alive_uses_current_pid() -> None:
    import os

    from app.utils.windows_utils import is_pid_alive

    assert is_pid_alive(os.getpid()) is True
    assert is_pid_alive(0) is False
    assert is_pid_alive(-1) is False
