"""Logging setup with rotation."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.core.config import get_default_logs_dir


def setup_logging(
    name: str,
    *,
    logfile: str,
    verbose: bool = False,
    logs_dir: Path | None = None,
) -> logging.Logger:
    directory = logs_dir or get_default_logs_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / logfile

    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers.clear()
    logger.propagate = False

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    fh = RotatingFileHandler(
        path,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    sh = logging.StreamHandler()
    sh.setLevel(logging.DEBUG if verbose else logging.INFO)
    sh.setFormatter(fmt)
    logger.addHandler(sh)

    # Child loggers (e.g. localsearch.agent.hotkeys) inherit handlers
    logger.propagate = False
    for child_name in (f"{name}.hotkeys", f"{name}.watcher"):
        child = logging.getLogger(child_name)
        child.setLevel(logger.level)
        child.handlers.clear()
        child.propagate = True

    if verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    return logger
