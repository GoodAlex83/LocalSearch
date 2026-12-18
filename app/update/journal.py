"""Update transaction journal for crash recovery."""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

PHASES = (
    "idle",
    "downloading",
    "verified",
    "assembling",
    "ready",
    "switching",
    "probing",
    "confirmed",
    "rolling_back",
    "failed",
    "done",
)


def journal_path(work_dir: Path | str) -> Path:
    return Path(work_dir) / "journal.json"


def load_journal(work_dir: Path | str) -> dict[str, Any] | None:
    path = journal_path(work_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def save_journal(work_dir: Path | str, data: dict[str, Any]) -> None:
    dest = Path(work_dir)
    dest.mkdir(parents=True, exist_ok=True)
    path = journal_path(dest)
    payload = dict(data)
    payload["updated_at"] = time.time()
    tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def new_journal(
    *,
    version: str,
    mode: str,
    previous_slot: str | None,
    target_slot: str,
    transaction_id: str | None = None,
) -> dict[str, Any]:
    return {
        "transaction_id": transaction_id or uuid.uuid4().hex,
        "version": version,
        "mode": mode,
        "phase": "idle",
        "previous_slot": previous_slot,
        "target_slot": target_slot,
        "error": "",
        "created_at": time.time(),
        "updated_at": time.time(),
    }


def set_phase(work_dir: Path | str, phase: str, **extra: Any) -> dict[str, Any]:
    if phase not in PHASES:
        raise ValueError(f"unknown phase: {phase}")
    data = load_journal(work_dir) or {}
    data["phase"] = phase
    data.update(extra)
    save_journal(work_dir, data)
    return data
