"""Application configuration stored under %LOCALAPPDATA%\\LocalSearch."""

from __future__ import annotations

import json
import os
import sys
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


APP_NAME = "LocalSearch"
CONFIG_FILENAME = "config.json"


DEFAULT_EXCLUDED_DIRECTORIES = [
    "$RECYCLE.BIN",
    "System Volume Information",
    ".git",
    ".svn",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".cursor",
    ".idea",
    ".vs",
    # High-churn OS / browser / tooling caches (path segment match)
    "Temp",
    "tmp",
    "Cache",
    "Code Cache",
    "GPUCache",
    "ShaderCache",
    "GrShaderCache",
    "Crashpad",
    "INetCache",
    "Temporary Internet Files",
    "CachedData",
    "PipelineCaches",
    # Google Drive Desktop / cloud internals
    ".shortcut-targets-by-id",
    ".Encrypted",
    ".tmp",
    ".Trash",
    ".trash",
    "lost+found",
]

DEFAULT_EXCLUDED_EXTENSIONS = [
    ".tmp",
    ".temp",
    ".bak",
    ".swp",
]

DEFAULT_EXCLUDED_PATTERNS = [
    "~$*",
    "Thumbs.db",
    "desktop.ini",
    "*.pyc",
]


def get_app_data_dir() -> Path:
    """Writable application data directory (never Program Files)."""
    local = os.environ.get("LOCALAPPDATA")
    if local:
        base = Path(local) / APP_NAME
    else:
        base = Path.home() / f".{APP_NAME.lower()}"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_default_database_path() -> Path:
    data_dir = get_app_data_dir() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "file_cache.db"


def get_default_logs_dir() -> Path:
    logs = get_app_data_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    return logs


def get_config_path() -> Path:
    return get_app_data_dir() / CONFIG_FILENAME


def get_lock_path() -> Path:
    return get_app_data_dir() / "indexer.lock"


def get_project_root() -> Path:
    """Project / install root (useful for development fixtures)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


@dataclass
class AppConfig:
    database_path: str = ""
    batch_size: int = 5000
    search_limit: int = 100
    search_debounce_ms: int = 150
    search_min_chars: int = 3
    max_content_file_size_mb: int = 50
    theme: str = "light"  # light | dark | dark_gray | system
    accent_color: str = "blue"  # blue | indigo | teal | orange | rose
    ui_font_scale: int = 100  # 90 | 100 | 115 | 130 (%)
    auto_index_on_start: bool = False
    excluded_directories: list[str] = field(
        default_factory=lambda: list(DEFAULT_EXCLUDED_DIRECTORIES)
    )
    excluded_extensions: list[str] = field(
        default_factory=lambda: list(DEFAULT_EXCLUDED_EXTENSIONS)
    )
    excluded_patterns: list[str] = field(
        default_factory=lambda: list(DEFAULT_EXCLUDED_PATTERNS)
    )
    worker_threads: int = 0  # 0 = auto (based on CPU count)
    first_run_completed: bool = False
    # Background agent / hotkey
    agent_autostart: bool = False
    agent_hotkey: str = "Ctrl+Shift+Space"
    agent_scan_interval_minutes: int = 30
    agent_watcher_enabled: bool = True
    agent_watcher_debounce_seconds: int = 45
    agent_scan_cooldown_seconds: int = 120
    # When USN live is healthy, full --scan only this often (hours). 0 = never auto.
    agent_usn_reconcile_hours: int = 24
    hide_to_tray_on_close: bool = True
    # Hotkey / tray «Показати пошук» opens compact overlay instead of full window
    overlay_on_hotkey: bool = True
    overlay_x: int = -1  # -1 = center on screen
    overlay_y: int = -1
    # Opt-in NTFS fast metadata (MFT enum / USN) — requires admin for volume handle
    ntfs_fast_index: bool = False
    ntfs_usn_live: bool = False
    metadata_backend: str = "auto"  # auto | mft | scandir
    # Offer once to move index DB onto an HDD (reduces SSD wear)
    hdd_index_offer_done: bool = False
    # Auto-update: GitHub Releases (default) or optional Cloudflare R2
    version: str = ""
    update_source: str = "github"  # github | r2
    github_repo: str = ""  # owner/name for Releases API
    update_base_url: str = ""
    update_channel: str = "https"
    installer_download_url: str = ""
    # Periodic silent update check while GUI is running (hours; min 1)
    update_check_interval_hours: int = 6
    # Tray agent: check for app updates at most this often (hours; default once/day)
    agent_update_check_hours: int = 24
    # Unix timestamp of last agent/app update check (persist across restarts)
    last_app_update_check_ts: float = 0.0
    # Last version the user dismissed from a tray update balloon (session+persist)
    dismissed_update_version: str = ""

    def resolved_database_path(self) -> Path:
        if self.database_path:
            return Path(self.database_path)
        return get_default_database_path()

    def max_content_bytes(self) -> int:
        return max(1, int(self.max_content_file_size_mb)) * 1024 * 1024

    def resolved_worker_threads(self) -> int:
        """Number of parser worker threads (at least 1)."""
        import os

        if self.worker_threads and self.worker_threads > 0:
            return max(1, min(32, int(self.worker_threads)))
        cpu = os.cpu_count() or 4
        # Cap: enough parallelism without thrashing disk / Google Drive
        return max(2, min(8, cpu))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppConfig:
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        filtered = {k: v for k, v in data.items() if k in known}
        cfg = cls(**filtered)
        if not cfg.database_path:
            cfg.database_path = str(get_default_database_path())
        cfg._ensure_update_defaults()
        return cfg

    def _ensure_update_defaults(self) -> None:
        from app import __version__ as pkg_version
        from app.update.update_channel import (
            DEFAULT_GITHUB_REPO,
            DEFAULT_INSTALLER_PAGE_URL,
            resolve_github_repo,
            resolve_update_base_url,
            resolve_update_source,
        )

        if not self.version:
            self.version = pkg_version
        src = resolve_update_source(
            {
                "update_source": self.update_source,
                "update_channel": self.update_channel,
            }
        )
        self.update_source = src
        if not self.github_repo:
            self.github_repo = resolve_github_repo({"github_repo": self.github_repo}) or (
                DEFAULT_GITHUB_REPO or ""
            )
        if not self.update_base_url:
            self.update_base_url = resolve_update_base_url(
                {"update_base_url": self.update_base_url}
            )
        if not self.installer_download_url:
            self.installer_download_url = DEFAULT_INSTALLER_PAGE_URL
        if not self.update_channel:
            self.update_channel = "https"

    def as_update_config(self) -> dict[str, Any]:
        return {
            "version": self.version or "",
            "update_source": self.update_source or "github",
            "github_repo": self.github_repo or "",
            "update_base_url": self.update_base_url or "",
            "update_channel": self.update_channel or "https",
            "installer_download_url": self.installer_download_url or "",
            "r2_public_base_url": self.update_base_url or "",
        }


def default_config() -> AppConfig:
    cfg = AppConfig()
    cfg.database_path = str(get_default_database_path())
    cfg._ensure_update_defaults()
    return cfg


def _merge_default_exclusions(cfg: AppConfig) -> bool:
    """Ensure newly added default exclusions appear in existing configs."""
    changed = False
    for item in DEFAULT_EXCLUDED_DIRECTORIES:
        if item not in cfg.excluded_directories:
            cfg.excluded_directories.append(item)
            changed = True
    for item in DEFAULT_EXCLUDED_EXTENSIONS:
        if item not in cfg.excluded_extensions:
            cfg.excluded_extensions.append(item)
            changed = True
    for item in DEFAULT_EXCLUDED_PATTERNS:
        if item not in cfg.excluded_patterns:
            cfg.excluded_patterns.append(item)
            changed = True
    return changed


def load_config() -> AppConfig:
    path = get_config_path()
    if not path.exists():
        cfg = default_config()
        save_config(cfg)
        return cfg
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("config root must be an object")
        cfg = AppConfig.from_dict(data)
        if _merge_default_exclusions(cfg):
            save_config(cfg)
        return cfg
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        cfg = default_config()
        save_config(cfg)
        return cfg


def save_config(config: AppConfig) -> None:
    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = deepcopy(config.to_dict())
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    tmp.replace(path)
