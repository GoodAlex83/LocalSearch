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


def consume_queue(max_items: int = 500) -> list[dict]:
    """Read and remove up to max_items events from the queue (agent side)."""
    path = queue_path()
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    if not lines:
        return []
    take = lines[:max_items]
    rest = lines[max_items:]
    try:
        if rest:
            path.write_text("\n".join(rest) + "\n", encoding="utf-8")
        else:
            path.write_text("", encoding="utf-8")
    except OSError:
        pass
    out: list[dict] = []
    for line in take:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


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


def _daemon_launch_parts() -> tuple[str, str, list[str]]:
    """
    Return (cwd, executable, argv_tail) for the elevated USN daemon.

    Frozen installs must use LocalSearch.exe --mft-daemon (not ``-m``).
    """
    root = get_project_root()
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        # Prefer LocalSearch.exe next to whatever frozen binary started us
        gui = exe.parent / "LocalSearch.exe"
        target = gui if gui.is_file() else exe
        return str(root), str(target), ["--mft-daemon"]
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


def install_helper() -> None:
    """Install elevated scheduled task that keeps the USN daemon running."""
    if sys.platform != "win32":
        raise RuntimeError("Windows only")
    tr = _schtasks_tr_command()
    create = (
        f'schtasks /Create /F /TN {SERVICE_TASK_NAME} /SC ONLOGON '
        f'/RL HIGHEST /TR "{tr}"'
    )
    run = f"schtasks /Run /TN {SERVICE_TASK_NAME}"
    _run_elevated_schtasks([create, run])
    if not is_helper_installed():
        raise RuntimeError(
            "Задачу Планувальника не створено. Підтвердіть UAC і повторіть."
        )
    cfg = load_config()
    cfg.ntfs_fast_index = True
    cfg.ntfs_usn_live = True
    cfg.metadata_backend = "mft"
    save_config(cfg)
    logger.info("Installed scheduled task %s /TR %s", SERVICE_TASK_NAME, tr)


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
                new_state, upsert, deleted = collect_changed_paths(
                    state, root_list, wait_ms=0
                )
                states[letter] = new_state
                for p in upsert:
                    events.append({"op": "upsert", "path": p, "ts": int(time.time())})
                for p in deleted:
                    events.append({"op": "delete", "path": p, "ts": int(time.time())})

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
