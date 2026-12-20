"""Pure-Python Win32 IPC helpers for graceful update shutdown (no PySide6)."""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

from app.utils.windows_utils import is_pid_alive

logger = logging.getLogger(__name__)

GUI_SERVER_NAME = "LocalSearchGuiSingleInstance"
AGENT_SERVER_NAME = "LocalSearchAgentSingleInstance"
GUI_MUTEX_NAME = "Local\\LocalSearchGuiSingleInstanceMutex"

_WAIT_OBJECT_0 = 0
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def send_local_quit(server_name: str, *, timeout_ms: int = 1000) -> bool:
    """Send QUIT\\n to a QLocalServer named pipe without importing PySide6."""
    if os.name != "nt" or not server_name:
        return False
    import ctypes

    pipe = f"\\\\.\\pipe\\{server_name}"
    try:
        ctypes.windll.kernel32.WaitNamedPipeW(pipe, int(timeout_ms))  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(pipe, "r+b", buffering=0) as fh:
            fh.write(b"QUIT\n")
            fh.flush()
        return True
    except OSError:
        try:
            with open(pipe, "wb", buffering=0) as fh:
                fh.write(b"QUIT\n")
                fh.flush()
            return True
        except OSError:
            return False


def gui_mutex_is_free() -> bool:
    """True when no GUI process currently owns the single-instance mutex."""
    if os.name != "nt":
        return True
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, GUI_MUTEX_NAME)
    if not handle:
        return True
    try:
        wait = kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0)
        if wait == _WAIT_OBJECT_0:
            kernel32.ReleaseMutex(ctypes.c_void_p(handle))
            return True
        return False
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def read_agent_lock_pid(app_data_dir: Path | None = None) -> int | None:
    """Return the live PID stored in agent.lock, or None if missing/stale."""
    if app_data_dir is None:
        from app.core.config import get_app_data_dir

        app_data_dir = get_app_data_dir()
    lock = Path(app_data_dir) / "agent.lock"
    if not lock.is_file():
        return None
    try:
        pid = int(lock.read_text(encoding="utf-8").strip() or "0")
    except (OSError, ValueError):
        return None
    return pid if pid > 0 and is_pid_alive(pid) else None


def terminate_pid_in_root(pid: int, root: Path) -> bool:
    """Terminate a single known PID only if its executable lives under *root*."""
    if os.name != "nt" or not pid or pid <= 0:
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    access = _PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_TERMINATE
    handle = kernel32.OpenProcess(access, False, int(pid))
    if not handle:
        return False
    try:
        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if not kernel32.QueryFullProcessImageNameW(
            handle, 0, buf, ctypes.byref(buf_len)
        ):
            return False
        exe_norm = os.path.normcase(os.path.normpath(buf.value))
        root_norm = os.path.normcase(os.path.normpath(str(Path(root).resolve()))).rstrip(
            "\\"
        )
        if not exe_norm.startswith(root_norm + "\\"):
            logger.warning("Refusing to terminate PID %s outside %s (%s)", pid, root, buf.value)
            return False
        if not kernel32.TerminateProcess(handle, 0):
            return False
        kernel32.WaitForSingleObject(handle, 3000)
        return True
    finally:
        kernel32.CloseHandle(handle)


def request_graceful_shutdown(
    root: Path,
    *,
    stop_agent: bool = True,
    timeout_s: float = 8.0,
) -> bool:
    """Ask running GUI (and optionally agent) to exit cleanly.

    Returns True if an agent process was running before shutdown.
    """
    from app.core.config import get_app_data_dir

    app_data = get_app_data_dir()
    agent_pid = read_agent_lock_pid(app_data)
    agent_was_running = agent_pid is not None

    send_local_quit(GUI_SERVER_NAME)
    if stop_agent:
        send_local_quit(AGENT_SERVER_NAME)

    deadline = time.monotonic() + max(0.0, float(timeout_s))
    while time.monotonic() < deadline:
        gui_gone = gui_mutex_is_free()
        agent_gone = (not stop_agent) or (read_agent_lock_pid(app_data) is None)
        if gui_gone and agent_gone:
            break
        time.sleep(0.1)

    if stop_agent and agent_pid is not None and is_pid_alive(agent_pid):
        # Older agent builds do not expose the QUIT named pipe.
        terminate_pid_in_root(agent_pid, root)
        if not is_pid_alive(agent_pid):
            try:
                lock = app_data / "agent.lock"
                if lock.is_file() and lock.read_text(encoding="utf-8").strip() == str(
                    agent_pid
                ):
                    lock.unlink(missing_ok=True)
            except OSError:
                pass

    return agent_was_running
