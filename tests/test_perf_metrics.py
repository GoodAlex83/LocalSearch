"""Indexer performance metrics helpers."""

from __future__ import annotations

from app.utils.perf_metrics import (
    IndexerPerfSession,
    _fmt_bytes,
    begin_indexer_perf,
    end_indexer_perf,
    sample_process_io,
)


def test_fmt_bytes():
    assert _fmt_bytes(500).endswith("B")
    assert "KB" in _fmt_bytes(2048)
    assert "MB" in _fmt_bytes(3 * 1024 * 1024)


def test_sample_process_io_windows_or_none():
    snap = sample_process_io()
    # On Windows we expect a snapshot; elsewhere None is fine.
    import os

    if os.name == "nt":
        assert snap is not None
        assert snap.read_bytes >= 0
        assert snap.rss_bytes >= 0
    else:
        assert snap is None or snap.rss_bytes >= 0


def test_similar_candidates_are_capped():
    from app.core.search_engine import ParsedQuery, SearchEngine

    seen: list[int] = []

    class FakeRows:
        def fetchall(self):
            return []

    class FakeConn:
        def execute(self, sql, params=None):
            if "LIMIT ?" in sql and "lower(f.filename)" in sql:
                seen.append(int(params[-1]))
            return FakeRows()

    engine = SearchEngine(FakeConn(), min_chars=2)  # type: ignore[arg-type]
    engine._similar_filename_results(
        "report",
        [],
        parsed=ParsedQuery(text="report"),
        document_type="all",
        limit=5,
    )
    assert seen == [max(5 * 40, 500)]


def test_watcher_reuses_one_timer():
    from app.agent.watcher import DebouncedRootWatcher

    fired: list[set[str]] = []
    watcher = DebouncedRootWatcher([], debounce_seconds=5.0, on_change=fired.append)
    watcher._roots = ["D:\\docs"]
    watcher._signal()
    first = watcher._timer
    assert first is not None
    watcher._record_path(r"D:\docs\a.txt")
    watcher._signal()
    assert watcher._timer is first
    watcher.stop()


def test_perf_session_writes(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.utils.perf_metrics.get_default_logs_dir", lambda: tmp_path
    )
    session = begin_indexer_perf("test_scan", note="unit")
    session.note_metadata_only(10)
    session.note_content_read(4096)
    session.maybe_sample(
        stats={"files_scanned": 10, "new": 1, "updated": 0, "unchanged": 9},
        force=True,
    )
    summary = end_indexer_perf(
        {"files_scanned": 10, "new": 1, "updated": 0, "unchanged": 9, "deleted": 0}
    )
    assert summary is not None
    assert (tmp_path / "indexer_perf.jsonl").is_file()
    assert (tmp_path / "indexer_perf.log").is_file()
    text = (tmp_path / "indexer_perf.log").read_text(encoding="utf-8")
    assert "SUMMARY" in text
    assert "test_scan" in text
