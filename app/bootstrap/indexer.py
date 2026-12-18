"""Root LocalSearchIndexer.exe bootstrap entry."""

from __future__ import annotations

from app.bootstrap.launcher import run

if __name__ == "__main__":
    raise SystemExit(run("LocalSearchIndexer.exe"))
