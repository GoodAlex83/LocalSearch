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
import subprocess
import sys
import time
from pathlib import Path

from app.core import database as db
from app.core.config import get_app_data_dir, get_project_root, load_config, save_config
from app.utils.logging_utils import setup_logging

logger = logging.getLogger("localsearch.mft_service")

SERVICE_TASK_NAME = "LocalSearchMftHelper"
QUEUE_FILENAME = "usn_queue.jsonl"
STATE_FILENAME = "usn_journal_state.json"
PID_FILENAME = "mft_service.pid"


def queue_path() -> Path:
    return get_app_data_dir() / QUEUE_FILENAME


def state_path() -> Path:
    return get_app_data_dir() / STATE_FILENAME


def pid_path() -> Path:
    return get_app_data_dir() / PID_FILENAME


def append_queue(events: list[dict]) -> None:
    if not events:
        return
    path = queue_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for ev in events:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")


def peek_queue(max_items: int = 500) -> tuple[list[dict], int]:
    """Read up to max_items events without removing them. Returns (events, line_count)."""
    path = queue_path()
    if not path.exists():
        return [], 0
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return [], 0
    if not lines:
        return [], 0
    take = lines[:max_items]
    out: list[dict] = []
    for line in take:
        text = line.strip()
        if not text:
            continue
        try:
            out.append(json.loads(text))
        except json.JSONDecodeError:
            continue
    return out, len(take)


def ack_queue(line_count: int) -> None:
    """Drop the first line_count source lines after a successful commit."""
    if line_count <= 0:
        return
    path = queue_path()
    if not path.exists():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    rest = lines[line_count:]
    try:
        if rest:
            path.write_text("\n".join(rest) + "\n", encoding="utf-8")
        else:
            path.write_text("", encoding="utf-8")
    except OSError:
        pass


def consume_queue(max_items: int = 500) -> list[dict]:
    """Read and remove up to max_items events. Prefer peek_queue + ack_queue."""
    events, count = peek_queue(max_items)
    ack_queue(count)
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
    path = pid_path()
    if not path.exists():
        return False
    try:
        pid = int(path.read_text(encoding="utf-8").strip() or "0")
    except ValueError:
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        exit_code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        kernel32.CloseHandle(handle)
        return bool(ok) and exit_code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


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


def run_daemon(*, poll_seconds: float = 2.0) -> int:
    """Poll USN journals for enabled scan roots; append path events to queue."""
    from app.indexer.ntfs_usn import (
        UsnJournalState,
        collect_changed_paths,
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

            events: list[dict] = []
            for letter, root_list in letters.items():
                state = states.get(letter)
                if state is None:
                    continue
                new_state, upsert, deleted, rescan_roots = collect_changed_paths(
                    state, root_list, wait_ms=0
                )
                states[letter] = new_state
                for p in upsert:
                    events.append({"op": "upsert", "path": p, "ts": int(time.time())})
                for p in deleted:
                    events.append({"op": "delete", "path": p, "ts": int(time.time())})
                for p in rescan_roots:
                    events.append({"op": "upsert", "path": p, "ts": int(time.time())})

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
