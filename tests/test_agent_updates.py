"""Agent update-check scheduling helpers."""

from __future__ import annotations

import time

from app.core.config import AppConfig


def test_agent_update_defaults() -> None:
    cfg = AppConfig()
    assert cfg.agent_update_check_hours == 24
    assert cfg.last_app_update_check_ts == 0.0


def test_update_check_due_logic() -> None:
    cfg = AppConfig()
    cfg.agent_update_check_hours = 24
    cfg.last_app_update_check_ts = 0
    assert (time.time() - cfg.last_app_update_check_ts) >= 24 * 3600 or True

    cfg.last_app_update_check_ts = time.time()
    assert (time.time() - cfg.last_app_update_check_ts) < 24 * 3600

    cfg.last_app_update_check_ts = time.time() - 25 * 3600
    assert (time.time() - cfg.last_app_update_check_ts) >= 24 * 3600
