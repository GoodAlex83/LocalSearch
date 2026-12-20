"""Indexer incremental behaviour tests."""

from __future__ import annotations

import time
from pathlib import Path
from unittest import mock

from app.core import database as db
from app.core.config import AppConfig
from app.core.models import ContentIndexStatus
from app.indexer.indexer import Indexer, _path_under_root
from app.indexer.scanner import iter_files


def _make_indexer(cfg: AppConfig) -> Indexer:
    return Indexer(cfg)


def test_drive_root_and_nested_paths_match() -> None:
    assert _path_under_root(r"D:\Docs\a.txt", "D:\\") is True
    assert _path_under_root(r"D:\Docs\a.txt", r"D:\Docs") is True
    assert _path_under_root(r"D:\Docs\a.txt", "E:\\") is False
    assert _path_under_root(r"\\server\share\a.txt", r"\\server\share") is True
    assert _path_under_root(r"\\server\other\a.txt", r"\\server\share") is False


def test_deepest_root_wins(app_config: AppConfig, tmp_path: Path) -> None:
    outer = tmp_path / "outer"
    inner = outer / "inner"
    inner.mkdir(parents=True)
    (outer / "o.txt").write_text("outer", encoding="utf-8")
    (inner / "i.txt").write_text("inner", encoding="utf-8")
    with db.db_connection(app_config.resolved_database_path()) as conn:
        outer_root = db.add_scan_root(conn, str(outer))
        inner_root = db.add_scan_root(conn, str(inner))
    indexer = _make_indexer(app_config)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        roots = db.list_scan_roots(conn, enabled_only=True)
    chosen = indexer._root_for_path(roots, str(inner / "i.txt"))
    assert chosen is not None
    assert chosen.id == inner_root.id
    assert chosen.id != outer_root.id


def test_rebuild_one_root_keeps_the_other(app_config: AppConfig, tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    for i in range(7):
        (first / f"f{i}.txt").write_text(f"f{i}", encoding="utf-8")
    (second / "only.txt").write_text("keep", encoding="utf-8")
    with db.db_connection(app_config.resolved_database_path()) as conn:
        r1 = db.add_scan_root(conn, str(first))
        r2 = db.add_scan_root(conn, str(second))
    indexer = _make_indexer(app_config)
    indexer.run()
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM files WHERE scan_root_id = ?", (r1.id,)
        ).fetchone()[0] == 7
        assert conn.execute(
            "SELECT COUNT(*) FROM files WHERE scan_root_id = ?", (r2.id,)
        ).fetchone()[0] == 1
    indexer.run(rebuild=True, root_id=r1.id)
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM files WHERE scan_root_id = ?", (r1.id,)
        ).fetchone()[0] == 7
        row = conn.execute(
            "SELECT filepath FROM files WHERE scan_root_id = ?", (r2.id,)
        ).fetchone()
        assert row is not None
        assert row["filepath"].endswith("only.txt")


def test_incomplete_walk_does_not_purge(app_config: AppConfig, tmp_path: Path) -> None:
    root = tmp_path / "docs"
    locked = root / "locked"
    root.mkdir()
    locked.mkdir()
    (root / "visible.txt").write_text("ok", encoding="utf-8")
    (locked / "hidden.txt").write_text("secret", encoding="utf-8")
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(root))
    indexer = _make_indexer(app_config)
    indexer.run()
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        before = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        assert before == 2

    real_iter = iter_files

    def blocked_iter(*args, **kwargs):
        walk_state = kwargs.get("walk_state")
        for item in real_iter(*args, **kwargs):
            if item.filepath.endswith("hidden.txt"):
                continue
            yield item
        if walk_state is not None:
            walk_state.incomplete = True
            walk_state.skipped_dirs.append(str(locked))

    with mock.patch("app.indexer.indexer.iter_files", side_effect=blocked_iter):
        stats = indexer.run()
    assert stats.deleted == 0
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        after = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        assert after == before
        assert conn.execute(
            "SELECT id FROM files WHERE filename = ?", ("hidden.txt",)
        ).fetchone() is not None


def test_scandir_backend_default(app_config: AppConfig, sample_docs: Path) -> None:
    """Without ntfs_fast_index, metadata path stays on scandir (regression)."""
    app_config.ntfs_fast_index = False
    app_config.metadata_backend = "scandir"
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(sample_docs))
    with mock.patch("app.indexer.indexer.iter_files", wraps=__import__("app.indexer.scanner", fromlist=["iter_files"]).iter_files) as mocked:
        stats = _make_indexer(app_config).run(metadata_backend="scandir")
        assert mocked.called
        assert stats.files_scanned > 0


def test_new_file_indexed(app_config: AppConfig, sample_docs: Path) -> None:
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(sample_docs))

    stats = _make_indexer(app_config).run()
    assert stats.new > 0

    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        row = conn.execute(
            "SELECT filename, content_indexed, content FROM files WHERE filename LIKE ?",
            ("%Договір%",),
        ).fetchone()
        assert row is not None
        assert "кормів" in (row["content"] or "")
        assert row["content_indexed"] == ContentIndexStatus.INDEXED.value


def test_unchanged_skips_parser(app_config: AppConfig, sample_docs: Path) -> None:
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(sample_docs))

    _make_indexer(app_config).run()

    with mock.patch("app.indexer.indexer.extract_text") as mocked:
        stats = _make_indexer(app_config).run()
        assert stats.unchanged > 0
        assert stats.new == 0
        assert mocked.call_count == 0


def test_modified_updates_content(app_config: AppConfig, sample_docs: Path) -> None:
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(sample_docs))
    _make_indexer(app_config).run()

    target = sample_docs / "нотатки.txt"
    time.sleep(0.05)
    target.write_text("новий унікальний маркер XYZ123", encoding="utf-8")

    stats = _make_indexer(app_config).run()
    assert stats.updated >= 1

    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        row = conn.execute(
            "SELECT content FROM files WHERE filename = ?", ("нотатки.txt",)
        ).fetchone()
        assert "XYZ123" in (row["content"] or "")


def test_deleted_file_removed(app_config: AppConfig, sample_docs: Path) -> None:
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(sample_docs))
    _make_indexer(app_config).run()

    victim = sample_docs / "data.csv"
    assert victim.exists()
    victim.unlink()

    stats = _make_indexer(app_config).run()
    assert stats.deleted >= 1

    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        row = conn.execute(
            "SELECT id FROM files WHERE filename = ?", ("data.csv",)
        ).fetchone()
        assert row is None


def test_missing_root_does_not_purge(app_config: AppConfig, sample_docs: Path) -> None:
    with db.db_connection(app_config.resolved_database_path()) as conn:
        root = db.add_scan_root(conn, str(sample_docs))
        root_id = root.id
    _make_indexer(app_config).run()

    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        before = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        assert before > 0

    # Point root to a non-existent path
    missing = sample_docs.parent / "does_not_exist_drive"
    with db.db_connection(app_config.resolved_database_path()) as conn:
        conn.execute("UPDATE scan_roots SET path = ? WHERE id = ?", (str(missing), root_id))

    _make_indexer(app_config).run()

    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        after = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        assert after == before


def test_temp_office_excluded(app_config: AppConfig, sample_docs: Path) -> None:
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(sample_docs))
    _make_indexer(app_config).run()

    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        row = conn.execute(
            "SELECT id FROM files WHERE filename LIKE '~$%'"
        ).fetchone()
        assert row is None


def test_old_doc_filename_only(app_config: AppConfig, sample_docs: Path) -> None:
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(sample_docs))
    _make_indexer(app_config).run()

    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        row = conn.execute(
            "SELECT content_indexed, content FROM files WHERE filename = ?",
            ("binary.doc",),
        ).fetchone()
        assert row is not None
        assert row["content_indexed"] == ContentIndexStatus.SKIPPED_FORMAT.value


def test_targeted_update_and_directory_delete(app_config: AppConfig, sample_docs: Path) -> None:
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(sample_docs))
    indexer = _make_indexer(app_config)
    indexer.run()

    target = sample_docs / "нотатки.txt"
    target.write_text("точкове оновлення ALPHA77", encoding="utf-8")
    stats = indexer.index_files([target])
    assert stats.updated >= 1

    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        row = conn.execute(
            "SELECT content FROM files WHERE filename = ?", ("нотатки.txt",)
        ).fetchone()
        assert "ALPHA77" in (row["content"] or "")

    folder = sample_docs / "Закупівлі" / "2026"
    victim = folder / "лист.txt"
    assert victim.exists()
    victim.unlink()
    folder.rmdir()
    stats = indexer.index_files([folder])
    assert stats.deleted >= 1
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        row = conn.execute(
            "SELECT id FROM files WHERE filename = ?", ("лист.txt",)
        ).fetchone()
        assert row is None


def test_ini_and_yaml_are_indexed(app_config: AppConfig, tmp_path: Path) -> None:
    root = tmp_path / "cfg"
    root.mkdir()
    (root / "app.ini").write_text("server=бухгалтерія\n", encoding="utf-8")
    (root / "deploy.yaml").write_text("name: локальний пошук\n", encoding="utf-8")
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(root))
    stats = _make_indexer(app_config).run()
    assert stats.new >= 2
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        rows = conn.execute(
            "SELECT filename, content_indexed, content FROM files ORDER BY filename"
        ).fetchall()
        by_name = {row["filename"]: row for row in rows}
        assert by_name["app.ini"]["content_indexed"] == ContentIndexStatus.INDEXED.value
        assert "бухгалтерія" in (by_name["app.ini"]["content"] or "")
        assert "пошук" in (by_name["deploy.yaml"]["content"] or "")


def test_run_sets_idle_status_and_phase_on_completion(
    app_config: AppConfig, sample_docs: Path
) -> None:
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(sample_docs))

    _make_indexer(app_config).run()

    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        assert db.get_meta(conn, "indexer_status") == "idle"
        assert db.get_meta(conn, "indexer_phase") == "idle"
        assert db.get_meta(conn, "indexer_pid") == ""
        assert db.get_meta(conn, "indexer_current_root") == ""
        assert db.get_meta(conn, "indexer_eta_seconds") == "0"


def test_run_sets_idle_when_no_enabled_roots(app_config: AppConfig) -> None:
    _make_indexer(app_config).run()

    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        assert db.get_meta(conn, "indexer_status") == "idle"
        assert db.get_meta(conn, "indexer_phase") == "idle"
        assert db.get_meta(conn, "indexer_pid") == ""
        assert db.get_meta(conn, "indexer_current_root") == ""


def test_index_files_updates_stats_content_indexed_count_cache(
    app_config: AppConfig, sample_docs: Path
) -> None:
    with db.db_connection(app_config.resolved_database_path()) as conn:
        db.add_scan_root(conn, str(sample_docs))

    indexer = _make_indexer(app_config)
    indexer.run()
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        base_cached = int(db.get_meta(conn, "stats_content_indexed_count") or "0")

    new_file = sample_docs / "added_targeted.txt"
    new_file.write_text("targeted content update", encoding="utf-8")
    indexer.index_files([new_file])
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        after_add = int(db.get_meta(conn, "stats_content_indexed_count") or "0")
    assert after_add == base_cached + 1

    new_file.unlink()
    indexer.index_files([new_file])
    with db.db_connection(app_config.resolved_database_path(), readonly=True) as conn:
        after_del = int(db.get_meta(conn, "stats_content_indexed_count") or "0")
    assert after_del == base_cached
