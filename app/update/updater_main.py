"""Updater.exe — download/verify/assemble/switch version slots; no PySide6."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import time
import traceback
import uuid
from pathlib import Path

from app.update.hashing import sha256_file
from app.update.journal import load_journal, new_journal, save_journal, set_phase
from app.update.paths import UnsafePathError, assert_no_reparse_points, normalize_rel_path, resolve_under
from app.update.plan import UpdatePlan, load_trusted_plan
from app.update.safe_zip import extract_zip_safe
from app.update.slots import (
    active_path,
    lock_path,
    new_slot_id,
    read_active,
    slot_path,
    slots_dir,
    updates_dir,
    write_active,
)
logger = logging.getLogger("localsearch.updater")

# These names belong to the install root. The process that is running one of
# them must not overwrite that file. The GitHub installer replaces the set.
_ROOT_INSTALLER_FILES = frozenset(
    {
        "localsearch.exe",
        "localsearchagent.exe",
        "localsearchindexer.exe",
        "updater.exe",
    }
)


def root_components_to_refresh(root: Path, entries: list[dict]) -> list[str]:
    """Root files whose bytes differ from the signed list. Nothing is written."""
    changed: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        rel = str(entry.get("path") or "").replace("\\", "/").lstrip("/")
        if not rel or rel.startswith("../") or ":" in rel:
            continue
        name = rel.rsplit("/", 1)[-1]
        folded = rel.casefold()
        managed = (
            folded in _ROOT_INSTALLER_FILES
            or folded.startswith("_internal/")
        )
        if not managed:
            continue
        digest = str(entry.get("sha256") or "").lower()
        target = root / rel
        if not digest or not target.is_file() or sha256_file(target).lower() != digest:
            changed.append(rel if folded.startswith("_internal/") else name)
    return changed


def _setup_logging(root: Path) -> None:
    log_dir = root / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "updater.log"
    except OSError:
        log_path = root / "updater.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(log_path, encoding="utf-8"),
        ],
    )


_held_lock = None


def _acquire_lock(root: Path):
    """Take the install lock and keep its handle open for this process."""
    global _held_lock
    from app.update.install_lock import InstallLock

    lock = InstallLock(root)
    lock.acquire()
    _held_lock = lock
    return lock


def _release_lock(root: Path) -> None:
    global _held_lock
    lock = _held_lock
    _held_lock = None
    if lock is not None:
        lock.release()
        return
    try:
        lock_path(root).unlink(missing_ok=True)
    except OSError:
        pass


def _kill_install_processes(root: Path) -> None:
    """Leave every process running.

    taskkill by image name also stops another copy and the updater's own
    children. A later step asks the running app to exit through its own channel.
    """
    logger.info("Not stopping processes by image name for %s", root)


def _disk_free(path: Path) -> int:
    usage = shutil.disk_usage(str(path))
    return int(usage.free)


def _progress_write(work: Path, phase: str, percent: int, message: str, **extra) -> None:
    payload = {
        "phase": phase,
        "percent": percent,
        "message": message,
        "updated_at": time.time(),
        **extra,
    }
    path = work / "progress.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def download_plan_files(plan: UpdatePlan, work: Path, on_progress=None) -> Path:
    """Download into work/staging_blobs; return staging root for assembled slot."""
    blobs = work / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    total = max(1, plan.download_bytes)
    done = 0
    from app.update.session import cancel_requested

    for item in plan.to_fetch:
        if cancel_requested(work):
            raise RuntimeError("Оновлення скасовано")
        dest = blobs / item.sha256
        if dest.is_file() and dest.stat().st_size == item.size:
            if sha256_file(dest).lower() == item.sha256.lower():
                done += item.size
                continue
            dest.unlink(missing_ok=True)

        # GitHub cannot host zero-byte release assets; materialize locally.
        empty_sha = __import__("hashlib").sha256(b"").hexdigest()
        materialized_empty = item.sha256.lower() == empty_sha and (
            item.size == 0 or str(item.url).startswith("empty://")
        )
        if materialized_empty:
            dest.write_bytes(b"")
            if sha256_file(dest).lower() != item.sha256.lower():
                raise RuntimeError(f"checksum mismatch for empty blob {item.sha256}")
            done += item.size
            continue

        last_pct = -1

        def cb(transferred: int, _total: int, _done=done, _size=item.size) -> None:
            nonlocal last_pct
            cur = _done + transferred
            pct = min(74, 5 + int(70 * cur / total))
            if pct == last_pct and transferred < _size:
                return
            last_pct = pct
            _progress_write(
                work,
                "downloading",
                pct,
                f"Завантаження {item.path}…",
                transferred=cur,
                total=total,
            )
            if on_progress:
                on_progress("downloading", pct, f"Завантаження {item.path}…", cur, total)

        import inspect

        from app.update.transfer import MissingBlob, download_verified, full_zip_fallback

        dl_kwargs: dict[str, object] = {"size": item.size, "sha256": item.sha256}
        try:
            sig = inspect.signature(download_verified)
            if "on_progress" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                dl_kwargs["on_progress"] = cb
        except (TypeError, ValueError):
            pass

        try:
            download_verified(item.url, dest, **dl_kwargs)  # type: ignore[arg-type]
            cb(item.size, item.size)
        except MissingBlob as exc:
            offer = full_zip_fallback(
                plan.version,
                plan.full_bytes,
                str((plan.manifest or {}).get("full", {}).get("url") or ""),
            )
            raise RuntimeError(
                f"Файл {item.path} відсутній у релізі {offer['version']}. "
                f"Повний пакет того самого релізу: {offer['bytes']} байт."
            ) from exc
        if dest.stat().st_size != item.size:
            raise RuntimeError(f"size mismatch for {item.sha256}")
        digest = sha256_file(dest)
        if digest.lower() != item.sha256.lower():
            raise RuntimeError(f"checksum mismatch for {item.sha256}")
        done += item.size
    return blobs


def assemble_slot_from_partial(
    plan: UpdatePlan,
    *,
    local_root: Path,
    blobs: Path,
    slot_dir: Path,
) -> None:
    """Build new slot from local copies + downloaded blobs."""
    if slot_dir.exists():
        shutil.rmtree(slot_dir)
    slot_dir.mkdir(parents=True)
    assert_no_reparse_points(slot_dir)

    # Map sha -> blob path
    blob_by_hash = {p.name.lower(): p for p in blobs.iterdir() if p.is_file()}

    for entry in plan.manifest["files"]:
        rel = normalize_rel_path(entry["path"])
        target = resolve_under(slot_dir, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = entry["sha256"].lower()
        size = int(entry["size"])
        from app.update.hashing import copy_file_hashed

        local = local_root / Path(*rel.split("/"))
        if local.is_file() and local.stat().st_size == size and sha256_file(local).lower() == digest:
            copied = copy_file_hashed(local, target)
            if copied.lower() != digest:
                raise RuntimeError(f"verify failed after local copy: {rel}")
            continue
        blob = blob_by_hash.get(digest)
        if blob is None:
            raise RuntimeError(f"missing blob for {rel}")
        copied = copy_file_hashed(blob, target)
        if target.stat().st_size != size or copied.lower() != digest:
            raise RuntimeError(f"verify failed after copy: {rel}")


def assemble_slot_from_zip(zip_path: Path, slot_dir: Path, expected_files: list[dict]) -> None:
    if slot_dir.exists():
        shutil.rmtree(slot_dir)
    slot_dir.mkdir(parents=True)
    # Full zip may contain either flat payload or already nested .updates/slots
    extract_zip_safe(zip_path, slot_dir)
    # If zip was a full install root with .updates/slots/<id>/..., lift payload
    nested = slot_dir / ".updates" / "slots"
    if nested.is_dir():
        kids = [p for p in nested.iterdir() if p.is_dir()]
        if len(kids) == 1:
            lifted = slot_dir.parent / (slot_dir.name + "_lift")
            if lifted.exists():
                shutil.rmtree(lifted)
            shutil.move(str(kids[0]), str(lifted))
            shutil.rmtree(slot_dir)
            shutil.move(str(lifted), str(slot_dir))
    # Verify inventory
    expected = {normalize_rel_path(e["path"]): e for e in expected_files}
    for rel, meta in expected.items():
        path = resolve_under(slot_dir, rel)
        if not path.is_file():
            raise RuntimeError(f"zip missing {rel}")
        if path.stat().st_size != int(meta["size"]):
            raise RuntimeError(f"zip size mismatch {rel}")
        if sha256_file(path).lower() != str(meta["sha256"]).lower():
            raise RuntimeError(f"zip hash mismatch {rel}")


def switch_active(
    root: Path,
    *,
    previous_slot: str | None,
    previous_version: str | None,
    target_slot: str,
    version: str,
    confirmed: bool,
) -> None:
    write_active(
        root,
        {
            "slot": target_slot,
            "version": version,
            "confirmed": confirmed,
            "previous_slot": previous_slot,
            "previous_version": previous_version,
        },
    )


def _profile_queue_path() -> Path | None:
    """Existing USN queue. A missing file is not created."""
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if not local:
        return None
    path = Path(local) / "LocalSearch" / "usn_queue.jsonl"
    return path if path.is_file() else None


def _existing_database_path() -> str:
    """Read the profile database path. Do not create a config or a database."""
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if not local:
        return ""
    cfg = Path(local) / "LocalSearch" / "config.json"
    if not cfg.is_file():
        return ""
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    raw = str(data.get("database_path") or "").strip() if isinstance(data, dict) else ""
    if raw and Path(raw).is_file():
        return raw
    return ""


def probe_and_confirm(
    root: Path,
    slot_dir: Path,
    *,
    version: str,
    transaction_id: str,
    also_start_agent: bool = False,
    timeout_s: float = 60.0,
) -> None:
    """Start GUI from new slot with probe env; wait for ready file, then stop probe."""
    del also_start_agent
    ready = updates_dir(root) / f"ready-{transaction_id}.flag"
    ready.unlink(missing_ok=True)
    gui = slot_dir / "LocalSearch.exe"
    if not gui.is_file():
        raise RuntimeError("LocalSearch.exe missing in new slot")
    from app.update.pyi_env import env_for_independent_frozen

    env = env_for_independent_frozen(
        extra={
            "LOCALSEARCH_INSTALL_ROOT": str(root),
            "LOCALSEARCH_SLOT_DIR": str(slot_dir),
            "LOCALSEARCH_UPDATE_PROBE": "1",
            "LOCALSEARCH_UPDATE_TRANSACTION": transaction_id,
            "LOCALSEARCH_UPDATE_EXPECT_VERSION": version,
            "LOCALSEARCH_UPDATE_DATABASE": _existing_database_path(),
        },
    )
    create = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [str(gui)],
        cwd=str(slot_dir),
        env=env,
        creationflags=create,
    )
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if ready.is_file():
            text = ready.read_text(encoding="utf-8", errors="replace")
            from app.update.probe import ready_is_accepted

            if ready_is_accepted(
                text,
                transaction=transaction_id,
                version=version,
                slot=slot_dir.name,
                pid=proc.pid,
            ):
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    try:
                        proc.kill()
                    except Exception:  # noqa: BLE001
                        pass
                return
        if proc.poll() is not None:
            raise RuntimeError(f"probe process exited early: {proc.returncode}")
        time.sleep(0.25)
    try:
        proc.terminate()
    except Exception:  # noqa: BLE001
        pass
    raise RuntimeError("probe timed out")


def launch_updated_app(
    root: Path,
    slot_dir: Path,
    *,
    also_start_agent: bool,
) -> None:
    """Close running GUI/agent cleanly, then open the confirmed slot."""
    from app.update.ipc import request_graceful_shutdown
    from app.update.pyi_env import env_for_independent_frozen

    agent_was_running = request_graceful_shutdown(
        root, stop_agent=True, timeout_s=8.0
    )
    create = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    run_env = env_for_independent_frozen(
        extra={
            "LOCALSEARCH_INSTALL_ROOT": str(root),
            "LOCALSEARCH_SLOT_DIR": str(slot_dir),
        },
    )
    gui = slot_dir / "LocalSearch.exe"
    if gui.is_file():
        subprocess.Popen(
            [str(gui)],
            cwd=str(slot_dir),
            env=run_env,
            creationflags=create,
        )
    if also_start_agent or agent_was_running:
        agent = slot_dir / "LocalSearchAgent.exe"
        if agent.is_file():
            subprocess.Popen(
                [str(agent)],
                cwd=str(slot_dir),
                env=run_env,
                creationflags=create,
            )


_PRE_CONFIRM = {
    "idle",
    "downloading",
    "verified",
    "assembling",
    "ready",
    "switching",
    "probing",
    "rolling_back",
    "failed",
}


def failure_action(phase: str) -> str:
    """A failure after confirmation keeps the new slot. Anything earlier rolls back."""
    if phase in {"confirmed", "done"}:
        return "keep"
    return "rollback"


def remember_running(journal: dict, *, gui: bool, agent: bool, helper: bool) -> dict:
    """Record what this update is allowed to start again. The helper is not implied."""
    updated = dict(journal)
    updated["was_running"] = {
        "gui": bool(gui),
        "agent": bool(agent),
        "helper": bool(helper),
    }
    return updated


def apply_phase_failure(root: Path, work: Path, journal: dict, phase: str) -> str:
    """Roll back an unconfirmed switch. Leave a confirmed slot in place."""
    action = failure_action(phase)
    if action == "keep":
        set_phase(work, "done", failed_phase=phase, cleanup_error=True)
        return "keep"
    set_phase(work, "rolling_back", failed_phase=phase)
    restore_previous_activation(root, journal)
    set_phase(
        work,
        "failed",
        failed_phase=phase,
        was_running=(journal.get("was_running") or {}),
    )
    return "rollback"


def postpone_switch(work: Path) -> None:
    """The database or queue is still busy. Do not change the active slot."""
    set_phase(work, "failed", error="postpone", postpone=True)


def restore_previous_activation(root: Path, journal: dict) -> str:
    """Point the install back at the previous slot, or clear a failed first switch."""
    prev = str(journal.get("previous_slot") or "").strip()
    prev_ver = str(journal.get("previous_version") or "").strip()
    if prev and slot_path(root, prev).is_dir():
        switch_active(
            root,
            previous_slot=prev,
            previous_version=prev_ver,
            target_slot=prev,
            version=prev_ver,
            confirmed=True,
        )
        return "restored"
    try:
        active_path(root).unlink(missing_ok=True)
    except OSError:
        pass
    return "cleared"


def finalize_confirmed(switch, cleanup) -> None:
    """A cleanup error after confirmation does not undo the new slot."""
    switch()
    try:
        cleanup()
    except Exception:  # noqa: BLE001
        logger.warning("Cleanup after confirmation failed", exc_info=True)


def rollback(root: Path, journal: dict) -> None:
    outcome = restore_previous_activation(root, journal)
    prev = journal.get("previous_slot")
    if outcome != "restored" or not prev:
        return
    # restart previous GUI
    if prev:
        gui = slot_path(root, str(prev)) / "LocalSearch.exe"
        if gui.is_file():
            from app.update.pyi_env import env_for_independent_frozen

            env = env_for_independent_frozen(
                extra={
                    "LOCALSEARCH_INSTALL_ROOT": str(root),
                    "LOCALSEARCH_SLOT_DIR": str(gui.parent),
                },
            )
            subprocess.Popen(
                [str(gui)],
                cwd=str(gui.parent),
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )


def prune_old_slots(root: Path, keep: set[str]) -> None:
    base = slots_dir(root)
    if not base.is_dir():
        return
    for child in base.iterdir():
        if not child.is_dir():
            continue
        if child.name in keep:
            continue
        try:
            shutil.rmtree(child)
        except OSError as exc:
            logger.warning("Failed to prune slot %s: %s", child, exc)


def run_install(args: argparse.Namespace) -> int:
    root = Path(args.install_dir).resolve()
    work = Path(args.work_dir).resolve() if args.work_dir else root / UPDATES_WORKDIR(root)
    work.mkdir(parents=True, exist_ok=True)
    _setup_logging(root)
    plan_path = Path(args.plan)
    raw_plan = json.loads(plan_path.read_text(encoding="utf-8"))
    lock = None
    try:
        lock = _acquire_lock(root)
        active = read_active(root) or {}
        previous_slot = str(active.get("slot") or "") or None
        previous_version = str(active.get("version") or "") or None
        if not active.get("confirmed", True):
            previous_slot = str(active.get("previous_slot") or previous_slot) or None
            previous_version = str(active.get("previous_version") or previous_version) or None
        from app.update.update_channel import resolve_github_repo

        local_root = slot_path(root, previous_slot) if previous_slot else root
        if previous_slot and not local_root.is_dir():
            local_root = root
        plan = load_trusted_plan(
            raw_plan,
            local_root=local_root,
            expected_repository=resolve_github_repo() or None,
        )

        target_slot = new_slot_id(plan.version)
        journal = new_journal(
            version=plan.version,
            mode=plan.mode,
            previous_slot=previous_slot,
            target_slot=target_slot,
        )
        journal["previous_version"] = previous_version
        if getattr(args, "resume", False):
            # Resume reuses verified blobs; signature was checked via load_trusted_plan.
            journal["resumed"] = True
            active_version = str((read_active(root) or {}).get("version") or "")
            journal["active_version_at_resume"] = active_version
        save_journal(work, journal)

        from app.update.plan import required_free_bytes

        unpacked = int(plan.full_bytes)
        listed = 0
        for key in ("files", "bootstrap_files"):
            for entry in (plan.manifest or {}).get(key) or []:
                if isinstance(entry, dict):
                    listed += int(entry.get("size") or 0)
        if listed:
            unpacked = max(unpacked, listed)
        need = required_free_bytes(plan.download_bytes, unpacked)
        free = _disk_free(root)
        if free < need:
            raise RuntimeError(f"Недостатньо місця на диску: потрібно ~{need}, вільно {free}")

        set_phase(work, "downloading")
        _progress_write(work, "downloading", 5, "Завантаження…")

        local_root = slot_path(root, previous_slot) if previous_slot else root
        if previous_slot and not local_root.is_dir():
            local_root = root

        blobs = download_plan_files(plan, work)
        set_phase(work, "verified")
        _progress_write(work, "verified", 80, "Перевірка завершена")

        _kill_install_processes(root)

        set_phase(work, "assembling")
        _progress_write(work, "assembling", 85, "Збирання нової версії…")
        slot_dir = slot_path(root, target_slot)

        if plan.mode == "full":
            zip_blob = work / "blobs" / plan.to_fetch[0].sha256
            # Also accept downloaded as update.zip name
            if not zip_blob.is_file():
                alt = work / "blobs" / "update.zip"
                zip_blob = alt if alt.is_file() else zip_blob
            assemble_slot_from_zip(zip_blob, slot_dir, plan.manifest["files"])
        else:
            assemble_slot_from_partial(plan, local_root=local_root, blobs=blobs, slot_dir=slot_dir)

        # Root EXEs and root _internal stay in place. The running Updater must
        # not replace itself. Only require the GitHub installer when the
        # bootstrap protocol changed or a root executable is actually missing.
        changed = root_components_to_refresh(
            root, plan.manifest.get("bootstrap_files") or []
        )
        protocol = int((plan.manifest or {}).get("bootstrap_protocol") or 1)
        missing_root = [
            name
            for name in (
                "LocalSearch.exe",
                "LocalSearchAgent.exe",
                "LocalSearchIndexer.exe",
                "Updater.exe",
            )
            if not (root / name).is_file()
        ]
        if changed and (protocol > 1 or missing_root):
            journal["root_refresh_required"] = changed
            from app.update.update_channel import resolve_installer_object_url

            journal["root_refresh_installer"] = resolve_installer_object_url()
            save_journal(work, journal)
            _progress_write(
                work,
                "assembling",
                88,
                "Слот зібрано. Кореневі файли оновить інсталятор GitHub.",
            )

        journal = remember_running(
            journal,
            gui=True,
            agent=bool(getattr(args, "also_start_agent", False)),
            helper=False,
        )
        save_journal(work, journal)
        from app.update.quiesce import wait_until_quiet

        db_text = _existing_database_path()
        queue = _profile_queue_path()
        if wait_until_quiet(
            database=Path(db_text) if db_text else None,
            queue=queue,
            timeout_s=5,
        ) == "postpone":
            postpone_switch(work)
            _progress_write(
                work,
                "failed",
                0,
                "База або черга ще зайняті. Закрийте LocalSearch і повторіть.",
            )
            return 3

        from app.update.session import cancel_requested

        if cancel_requested(work):
            set_phase(work, "failed", error="cancelled")
            _progress_write(
                work,
                "failed",
                0,
                "Скасовано до перемикання. Пошук лишається доступним.",
            )
            return 4

        set_phase(work, "switching")
        switch_active(
            root,
            previous_slot=previous_slot,
            previous_version=previous_version,
            target_slot=target_slot,
            version=plan.version,
            confirmed=False,
        )

        set_phase(work, "probing")
        _progress_write(work, "probing", 92, "Перевірка запуску…")
        try:
            probe_and_confirm(
                root,
                slot_dir,
                version=plan.version,
                transaction_id=str(journal["transaction_id"]),
                also_start_agent=bool(args.also_start_agent),
            )
        except Exception:
            apply_phase_failure(root, work, journal, "probing")
            _progress_write(work, "failed", 0, "Відкат після невдалого запуску")
            return 2

        def _confirm() -> None:
            switch_active(
                root,
                previous_slot=previous_slot,
                previous_version=previous_version,
                target_slot=target_slot,
                version=plan.version,
                confirmed=True,
            )

        def _cleanup() -> None:
            keep = {target_slot}
            if previous_slot:
                keep.add(previous_slot)
            prune_old_slots(root, keep)
            set_phase(work, "done")
            _progress_write(work, "done", 100, "Оновлення встановлено")
            blob_dir = work / "blobs"
            if blob_dir.exists():
                shutil.rmtree(blob_dir)

        finalize_confirmed(_confirm, _cleanup)
        try:
            launch_updated_app(
                root,
                slot_dir,
                also_start_agent=bool(args.also_start_agent),
            )
        except Exception:  # noqa: BLE001
            logger.warning("Failed to relaunch updated app", exc_info=True)
        return 0
    except Exception as exc:  # noqa: BLE001
        logger.exception("Update failed")
        try:
            set_phase(work, "failed", error=str(exc))
            _progress_write(work, "failed", 0, str(exc))
        except Exception:  # noqa: BLE001
            pass
        return 1
    finally:
        if lock is not None:
            _release_lock(root)


def UPDATES_WORKDIR(root: Path) -> Path:
    return updates_dir(root) / f"work_{uuid.uuid4().hex[:10]}"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="Updater")
    p.add_argument("--install-dir", required=True)
    p.add_argument("--plan", required=True, help="Path to plan.json")
    p.add_argument("--work-dir", default="")
    p.add_argument("--also-start-agent", action="store_true")
    p.add_argument("--resume", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(argv)
    return run_install(args)


if __name__ == "__main__":
    raise SystemExit(main())
