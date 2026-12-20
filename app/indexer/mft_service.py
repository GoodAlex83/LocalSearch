"""Elevated NTFS helper: USN live updates + optional Windows service / task install.

Run modes:
  python -m app.indexer.mft_service --daemon   # poll USN, write queue for agent
  python -m app.indexer.mft_service --install  # elevated scheduled task (highest)
  python -m app.indexer.mft_service --uninstall
  python -m app.indexer.mft_service --status

Does not read file contents — only path metadata from the USN journal.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.core import database as db
from app.core.config import get_app_data_dir, get_project_root, load_config, save_config
from app.utils.logging_utils import setup_logging

logger = logging.getLogger("localsearch.mft_service")

SERVICE_TASK_NAME = "LocalSearchMftHelper"
QUEUE_FILENAME = "usn_queue.jsonl"
MAX_QUEUE_BYTES = 10 * 1024 * 1024
_QUEUE_THREAD_LOCK = threading.Lock()
STATE_FILENAME = "usn_journal_state.json"
PID_FILENAME = "mft_service.pid"


def queue_path() -> Path:
    return get_app_data_dir() / QUEUE_FILENAME


def state_path() -> Path:
    return get_app_data_dir() / STATE_FILENAME


def pid_path() -> Path:
    return get_app_data_dir() / PID_FILENAME


@contextmanager
def _queue_lock(path: Path) -> Iterator[None]:
    """Serialize queue readers and writers across threads and processes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    _QUEUE_THREAD_LOCK.acquire()
    handle = None
    try:
        handle = lock_path.open("a+b")
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if handle is not None:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            handle.close()
        _QUEUE_THREAD_LOCK.release()


def _write_reconcile_marker_unlocked(path: Path) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    marker = {"op": "reconcile", "reason": "queue_overflow", "ts": int(time.time())}
    try:
        with tmp.open("wb") as fh:
            fh.write((json.dumps(marker, ensure_ascii=False) + "\n").encode("utf-8"))
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _peek_unlocked(path: Path, max_items: int) -> tuple[list[dict], int]:
    if max_items <= 0 or not path.exists():
        return [], 0
    out: list[dict] = []
    raw_count = 0
    try:
        with path.open("rb") as fh:
            for _ in range(max_items):
                raw = fh.readline()
                if not raw:
                    break
                raw_count += 1
                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    obj = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    out.append(obj)
    except OSError:
        return [], 0
    return out, raw_count


def _ack_unlocked(path: Path, line_count: int) -> None:
    if line_count <= 0 or not path.exists():
        return
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with path.open("rb") as src, tmp.open("wb") as dst:
            for _ in range(line_count):
                if not src.readline():
                    break
            shutil.copyfileobj(src, dst)
        os.replace(tmp, path)
    except OSError:
        pass
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def append_queue(events: list[dict]) -> None:
    if not events:
        return
    path = queue_path()
    payload = "".join(json.dumps(ev, ensure_ascii=False) + "\n" for ev in events).encode(
        "utf-8"
    )
    with _queue_lock(path):
        cur_size = path.stat().st_size if path.exists() else 0
        if cur_size >= MAX_QUEUE_BYTES or cur_size + len(payload) > MAX_QUEUE_BYTES:
            logger.warning(
                "USN queue exceeded %d bytes; collapsing to reconcile marker",
                MAX_QUEUE_BYTES,
            )
            _write_reconcile_marker_unlocked(path)
            return
        with path.open("ab") as fh:
            fh.write(payload)


def peek_queue(max_items: int = 500) -> tuple[list[dict], int]:
    """Read up to max_items events without removing them. Returns (events, line_count)."""
    path = queue_path()
    if max_items <= 0 or not path.exists():
        return [], 0
    with _queue_lock(path):
        return _peek_unlocked(path, max_items)


def ack_queue(line_count: int) -> None:
    """Drop the first line_count source lines after a successful commit."""
    if line_count <= 0:
        return
    path = queue_path()
    with _queue_lock(path):
        _ack_unlocked(path, line_count)


def consume_queue(max_items: int = 500) -> list[dict]:
    """Read and remove up to max_items events. Prefer peek_queue + ack_queue."""
    path = queue_path()
    with _queue_lock(path):
        events, count = _peek_unlocked(path, max_items)
        _ack_unlocked(path, count)
        return events


def load_states() -> dict[str, dict]:
    path = state_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_states(states: dict[str, dict]) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(states, indent=2), encoding="utf-8")
    tmp.replace(path)


def _path_is_in_slot(path: Path) -> bool:
    parts = [part.casefold() for part in path.resolve().parts]
    return ".updates" in parts and "slots" in parts


def _command_points_at_slot(command: str) -> bool:
    text = command.replace("/", "\\").casefold()
    return "\\.updates\\slots\\" in text


def stable_helper_executable() -> Path | None:
    """Root LocalSearch.exe. Never an EXE inside .updates/slots."""
    if not getattr(sys, "frozen", False):
        return None
    from app.update.slots import install_root_from_exe

    root = install_root_from_exe(sys.executable)
    exe = (root / "LocalSearch.exe").resolve()
    if _path_is_in_slot(exe) or not exe.is_file():
        return None
    return exe


def parse_scheduled_task(text: str) -> dict:
    """Read enabled state and the command from schtasks /Query /V /FO LIST output."""
    enabled: bool | None = None
    command = ""
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key_l = key.strip().casefold()
        value_s = value.strip()
        if "task to run" in key_l or "завдання для виконання" in key_l:
            command = value_s
        if "scheduled task state" in key_l or "стан запланованого завдання" in key_l:
            low = value_s.casefold()
            if "disabled" in low or "вимк" in low:
                enabled = False
            elif "enabled" in low or "увімк" in low:
                enabled = True
    return {"enabled": enabled, "command": command}


def helper_migration_commands(
    *,
    new_exe: Path | None,
    query_text: str | None,
    dev_command: str | None = None,
) -> dict:
    """Plan the scheduled-task change. A disabled task stays disabled."""
    if new_exe is not None and (_path_is_in_slot(new_exe) or '"' in str(new_exe)):
        return {
            "action": "refuse",
            "commands": [],
            "indexing": "normal",
            "message": "Завдання NTFS не можна запускати зі слота версії.",
        }
    if new_exe is not None:
        tr = f"{new_exe} --mft-daemon"
    elif dev_command and not _command_points_at_slot(dev_command):
        tr = dev_command
    else:
        return {
            "action": "refuse",
            "commands": [],
            "indexing": "normal",
            "message": "Немає кореневого LocalSearch.exe. Залишено звичайну індексацію.",
        }
    if _command_points_at_slot(tr):
        return {
            "action": "refuse",
            "commands": [],
            "indexing": "normal",
            "message": "Завдання NTFS не можна запускати зі слота версії.",
        }

    current = parse_scheduled_task(query_text or "")
    if query_text and current["enabled"] is False:
        return {
            "action": "unchanged",
            "commands": [],
            "indexing": "normal",
            "message": "Завдання вимкнене. Воно лишається вимкненим.",
        }
    if (
        current["command"]
        and not _command_points_at_slot(current["command"])
        and current["command"].casefold().strip('"') == tr.casefold()
    ):
        return {
            "action": "unchanged",
            "commands": [],
            "indexing": "mft",
            "message": "Завдання вже вказує на корінь встановлення.",
        }

    create = (
        f"schtasks /Create /F /TN {SERVICE_TASK_NAME} /SC ONLOGON "
        f'/RL HIGHEST /TR "{tr}"'
    )
    commands = [create]
    if not query_text:
        commands.append(f"schtasks /Run /TN {SERVICE_TASK_NAME}")
    return {
        "action": "migrate",
        "commands": commands,
        "indexing": "mft",
        "message": "Потрібен UAC, щоб перенести завдання на кореневий файл.",
    }


def query_helper_task() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        return subprocess.check_output(
            ["schtasks", "/Query", "/TN", SERVICE_TASK_NAME, "/V", "/FO", "LIST"],
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.CalledProcessError):
        return None


def _save_indexing_mode(mode: str) -> None:
    cfg = load_config()
    if mode == "mft":
        cfg.ntfs_fast_index = True
        cfg.ntfs_usn_live = True
        cfg.metadata_backend = "mft"
    else:
        cfg.ntfs_usn_live = False
        cfg.metadata_backend = "scandir"
    save_config(cfg)


def apply_helper_plan(plan: dict) -> dict:
    """Run the planned UAC command. Refusal leaves the existing task and normal indexing."""
    if plan.get("action") == "unchanged":
        if plan.get("indexing") == "mft":
            _save_indexing_mode("mft")
        return plan
    if plan.get("action") != "migrate":
        _save_indexing_mode("normal")
        return plan
    try:
        _run_elevated_schtasks(list(plan.get("commands") or []))
    except (PermissionError, RuntimeError) as exc:
        _save_indexing_mode("normal")
        return {
            **plan,
            "action": "refused",
            "indexing": "normal",
            "message": f"UAC відхилено. Залишено звичайну індексацію. {exc}",
        }
    _save_indexing_mode("mft")
    return plan


def _daemon_launch_parts() -> tuple[str, str, list[str]]:
    """
    Return (cwd, executable, argv_tail) for the elevated USN daemon.

    Frozen installs must use the root LocalSearch.exe, never a version slot.
    """
    root = get_project_root()
    if getattr(sys, "frozen", False):
        target = stable_helper_executable()
        if target is None:
            raise RuntimeError("Немає кореневого LocalSearch.exe поза слотом")
        return str(target.parent), str(target), ["--mft-daemon"]
    py = sys.executable
    if py.lower().endswith("python.exe"):
        pyw = Path(py).with_name("pythonw.exe")
        if pyw.exists():
            py = str(pyw)
    return str(root), py, ["-m", "app.indexer.mft_service", "--daemon"]


def is_helper_installed() -> bool:
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.check_output(
            ["schtasks", "/Query", "/TN", SERVICE_TASK_NAME],
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return SERVICE_TASK_NAME in out or "LocalSearch" in out
    except (OSError, subprocess.CalledProcessError):
        return False


def is_helper_running() -> bool:
    from app.utils.windows_utils import is_pid_alive

    path = pid_path()
    if not path.exists():
        return False
    try:
        pid = int(path.read_text(encoding="utf-8").strip() or "0")
    except ValueError:
        return False
    return is_pid_alive(pid)


def helper_bat_path() -> Path:
    return get_app_data_dir() / "run_mft_helper.bat"


def _write_helper_bat() -> Path:
    """Write a launcher bat so schtasks /TR needs no nested quoting."""
    cwd, exe, args = _daemon_launch_parts()
    bat = helper_bat_path()
    bat.parent.mkdir(parents=True, exist_ok=True)
    arg_line = " ".join(args)
    bat.write_text(
        "\r\n".join(
            [
                "@echo off",
                f'cd /d "{cwd}"',
                f'"{exe}" {arg_line}',
                "",
            ]
        ),
        encoding="utf-8",
        newline="\r\n",
    )
    return bat


def _run_elevated_schtasks(commands: list[str]) -> None:
    """Write a temp .cmd and elevate it with ShellExecuteEx(runas) so UAC appears."""
    from app.utils.windows_utils import run_elevated_cmd_script

    script = get_app_data_dir() / "elevate_mft_helper.cmd"
    lines = ["@echo off", "setlocal"]
    for cmd in commands:
        lines.append(cmd)
        lines.append("if errorlevel 1 exit /b 1")
    lines.extend(["exit /b 0", ""])
    script.write_text("\r\n".join(lines), encoding="utf-8", newline="\r\n")
    code = run_elevated_cmd_script(script)
    if code != 0:
        raise RuntimeError(f"Elevated install failed (exit={code})")


def _schtasks_tr_command() -> str:
    """
    Task action without a .bat wrapper — .bat opens a visible cmd.exe window.
    Windowed LocalSearch.exe --mft-daemon has no console.

    Returned string is placed inside one pair of quotes for schtasks /TR:
    /TR "C:\\...\\LocalSearch.exe --mft-daemon"
    """
    _cwd, exe, args = _daemon_launch_parts()
    # Keep bat for manual diagnostics only (not used by the scheduled task).
    _write_helper_bat()
    return " ".join([exe, *args])


def install_helper() -> dict:
    """Point the elevated task at the root EXE. Never at a version slot.

    UAC is explicit. A disabled task stays disabled. If UAC is refused, the
    existing task is left untouched and indexing stays on the normal scanner.
    """
    if sys.platform != "win32":
        raise RuntimeError("Windows only")
    if getattr(sys, "frozen", False):
        exe = stable_helper_executable()
        dev_command = None
    else:
        exe = None
        _cwd, py, args = _daemon_launch_parts()
        dev_command = " ".join([py, *args])
    plan = helper_migration_commands(
        new_exe=exe,
        query_text=query_helper_task(),
        dev_command=dev_command,
    )
    result = apply_helper_plan(plan)
    logger.info("NTFS helper plan %s: %s", result.get("action"), result.get("message"))
    return result


def uninstall_helper() -> None:
    if sys.platform != "win32":
        return
    delete = f"schtasks /Delete /F /TN {SERVICE_TASK_NAME}"
    try:
        _run_elevated_schtasks([delete])
    except PermissionError:
        raise
    except Exception:
        # Still clean local files if delete failed after cancel
        pass
    try:
        pid_path().unlink(missing_ok=True)
    except OSError:
        pass
    try:
        helper_bat_path().unlink(missing_ok=True)
    except OSError:
        pass
    cfg = load_config()
    cfg.ntfs_usn_live = False
    # Keep ntfs_fast_index as user preference; only clear usn live
    save_config(cfg)
    logger.info("Uninstalled scheduled task %s", SERVICE_TASK_NAME)


def _write_pid() -> None:
    pid_path().parent.mkdir(parents=True, exist_ok=True)
    pid_path().write_text(str(os.getpid()), encoding="utf-8")


def _clear_pid() -> None:
    try:
        if pid_path().exists() and pid_path().read_text(encoding="utf-8").strip() == str(
            os.getpid()
        ):
            pid_path().unlink(missing_ok=True)
    except OSError:
        pass


def _mark_db_needs_reconcile(db_path: Path) -> None:
    try:
        db.ensure_db(db_path)
        with db.db_connection(db_path) as conn:
            db.set_meta(conn, "needs_reconcile", "1")
    except Exception:
        logger.debug("Could not mark needs_reconcile in DB", exc_info=True)


def _poll_letters(
    db_path: Path,
    states: dict[str, Any],
    letters: dict[str, list[str]],
) -> list[dict]:
    from app.indexer.ntfs_usn import collect_changed_paths

    events: list[dict] = []
    for letter, root_list in letters.items():
        state = states.get(letter)
        if state is None:
            continue
        new_state, upsert, deleted, rescan_roots = collect_changed_paths(
            state, root_list, wait_ms=0
        )
        states[letter] = new_state
        if getattr(new_state, "needs_reconcile", False):
            _mark_db_needs_reconcile(db_path)
            events.append(
                {
                    "op": "reconcile",
                    "reason": f"usn_journal_error:{letter}",
                    "ts": int(time.time()),
                }
            )
            new_state.needs_reconcile = False
        for p in upsert:
            events.append({"op": "upsert", "path": p, "ts": int(time.time())})
        for p in deleted:
            events.append({"op": "delete", "path": p, "ts": int(time.time())})
        for p in rescan_roots:
            events.append({"op": "upsert", "path": p, "ts": int(time.time())})
    return events


def run_daemon(*, poll_seconds: float = 2.0) -> int:
    """Poll USN journals for enabled scan roots; append path events to queue."""
    from app.indexer.ntfs_usn import (
        UsnJournalState,
        start_journal_for_root,
    )

    setup_logging("localsearch.mft_service", logfile="mft_service.log")
    _write_pid()
    logger.info("MFT/USN helper daemon started pid=%s", os.getpid())
    try:
        states: dict[str, UsnJournalState] = {}
        raw = load_states()
        for letter, st in raw.items():
            try:
                states[letter] = UsnJournalState(
                    letter=letter.upper(),
                    journal_id=int(st["journal_id"]),
                    next_usn=int(st["next_usn"]),
                )
            except (KeyError, TypeError, ValueError):
                continue

        while True:
            cfg = load_config()
            if not getattr(cfg, "ntfs_usn_live", False) and not getattr(
                cfg, "ntfs_fast_index", False
            ):
                time.sleep(poll_seconds)
                continue

            db.ensure_db(cfg.resolved_database_path())
            with db.db_connection(cfg.resolved_database_path(), readonly=True) as conn:
                roots = [r.path for r in db.list_scan_roots(conn, enabled_only=True)]

            # Ensure journal state per drive letter
            letters: dict[str, list[str]] = {}
            for root in roots:
                st = start_journal_for_root(root)
                if st is None:
                    continue
                letters.setdefault(st.letter, []).append(root)
                if st.letter not in states:
                    states[st.letter] = st

            events = _poll_letters(cfg.resolved_database_path(), states, letters)

            if events:
                append_queue(events)
                logger.info("Queued %d USN path events", len(events))

            save_states(
                {
                    letter: {
                        "journal_id": s.journal_id,
                        "next_usn": s.next_usn,
                    }
                    for letter, s in states.items()
                }
            )
            time.sleep(poll_seconds)
    except KeyboardInterrupt:
        logger.info("Daemon interrupted")
    finally:
        _clear_pid()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LocalSearch NTFS MFT/USN helper")
    parser.add_argument("--daemon", action="store_true", help="Run USN poll loop")
    parser.add_argument("--install", action="store_true", help="Install elevated task")
    parser.add_argument("--uninstall", action="store_true", help="Remove elevated task")
    parser.add_argument("--status", action="store_true", help="Print helper status")
    args = parser.parse_args(argv)

    if args.install:
        install_helper()
        print("installed")
        return 0
    if args.uninstall:
        uninstall_helper()
        print("uninstalled")
        return 0
    if args.status:
        print(
            json.dumps(
                {
                    "installed": is_helper_installed(),
                    "running": is_helper_running(),
                    "queue": str(queue_path()),
                },
                indent=2,
            )
        )
        return 0
    if args.daemon:
        return run_daemon()

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
