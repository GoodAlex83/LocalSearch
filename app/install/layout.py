"""Separate install directory, profile directory, and database path."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from app.core.config import get_app_data_dir


def profile_dir() -> Path:
    """Per-user profile. Independent from the folder that holds the executables."""
    return get_app_data_dir()


def default_database_path(profile: Path | None = None) -> Path:
    root = profile or profile_dir()
    return root / "data" / "file_cache.db"


def prepare_client_config(
    version: str,
    install_dir: str,
    profile_dir: Path | None = None,
) -> dict:
    """Write profile config. Keep an existing database path and never create an empty DB.

    A config that already lives in the profile wins over a copy inside the install folder.
    """
    profile = Path(profile_dir) if profile_dir is not None else profile_dir_default()
    profile.mkdir(parents=True, exist_ok=True)
    cfg_path = profile / "config.json"
    existing: dict = {}
    if cfg_path.is_file():
        backup = cfg_path.with_name("config.json.bak")
        shutil.copy2(cfg_path, backup)
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = {}

    if not existing.get("database_path"):
        legacy = Path(install_dir) / "config.json"
        if legacy.is_file():
            try:
                old = json.loads(legacy.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                old = {}
            if isinstance(old, dict) and old.get("database_path"):
                existing["database_path"] = old["database_path"]

    db = str(existing.get("database_path") or default_database_path(profile))
    existing["database_path"] = db
    existing["version"] = version
    existing["install_dir"] = os.path.abspath(install_dir)
    existing["update_source"] = "github"
    if not existing.get("github_repo"):
        existing["github_repo"] = "GoodAlex83/LocalSearch"
    cfg_path.write_text(
        json.dumps(existing, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    # Do not create the database file. An existing file must stay byte-for-byte.
    return existing


def profile_dir_default() -> Path:
    return profile_dir()
