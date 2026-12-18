"""Measure search latency on a synthetic index (dev machine only).

Example:
  python scripts/bench_search.py --files 10000 --queries 20
"""

from __future__ import annotations

import argparse
import statistics
import tempfile
import time
from pathlib import Path

from app.core import database as db
from app.core.config import AppConfig
from app.core.models import SearchMode
from app.core.search_engine import SearchEngine
from app.indexer.indexer import Indexer


def _build_tree(root: Path, n: int) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        folder = root / f"bucket-{i % 50}"
        folder.mkdir(exist_ok=True)
        name = f"файл-{i}.txt" if i % 17 == 0 else f"file-{i}.txt"
        (folder / name).write_text(f"content {i} договір", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--files", type=int, default=2000)
    parser.add_argument("--queries", type=int, default=15)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ls-bench-") as tmp:
        base = Path(tmp)
        docs = base / "docs"
        _build_tree(docs, args.files)
        cfg = AppConfig()
        cfg.database_path = str(base / "index.db")
        cfg.search_min_chars = 2
        db.ensure_db(cfg.resolved_database_path())
        with db.db_connection(cfg.resolved_database_path()) as conn:
            db.add_scan_root(conn, str(docs))
        t0 = time.perf_counter()
        Indexer(cfg).run()
        index_s = time.perf_counter() - t0
        cold: list[float] = []
        warm: list[float] = []
        with db.db_connection(cfg.resolved_database_path(), readonly=True) as conn:
            engine = SearchEngine(conn, min_chars=2)
            for i in range(args.queries):
                q = "договір" if i % 2 == 0 else f"file-{i * 3}"
                start = time.perf_counter()
                page = engine.search_page(q, mode=SearchMode.EVERYWHERE, limit=20)
                cold.append((time.perf_counter() - start) * 1000)
                _ = page.results
                start = time.perf_counter()
                engine.search_page(q, mode=SearchMode.EVERYWHERE, limit=20)
                warm.append((time.perf_counter() - start) * 1000)
        print(f"files={args.files} index_s={index_s:.2f}")
        print(
            "cold_ms p50={:.1f} p95={:.1f} first={:.1f}".format(
                statistics.median(cold),
                statistics.quantiles(cold, n=20)[18] if len(cold) >= 20 else max(cold),
                cold[0],
            )
        )
        print(
            "warm_ms p50={:.1f} p95={:.1f}".format(
                statistics.median(warm),
                statistics.quantiles(warm, n=20)[18] if len(warm) >= 20 else max(warm),
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
