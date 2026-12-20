"""Windows-specific helpers: open file, reveal in Explorer, indexer process."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def is_pid_alive(pid: int | None) -> bool:
    """Return True if a process with *pid* is currently running (STILL_ACTIVE on Windows)."""
    if not pid or pid <= 0:
        return False
    target = int(pid)
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        # PROCESS_QUERY_LIMITED_INFORMATION
        handle = kernel32.OpenProcess(0x1000, False, target)
        if not handle:
            return False
        exit_code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        kernel32.CloseHandle(handle)
        # STILL_ACTIVE = 259
        return bool(ok) and exit_code.value == 259
    try:
        os.kill(target, 0)
        return True
    except OSError:
        return False


def open_file(filepath: str) -> None:
    """Open file with the default associated application."""
    path = Path(filepath)
    if not path.exists():
        raise FileNotFoundError(filepath)
    os.startfile(str(path))  # type: ignore[attr-defined]


def reveal_in_explorer(filepath: str) -> None:
    """Open Explorer with the file selected (falls back to parent folder).

    ``explorer /select,path`` breaks on spaces/Cyrillic and often opens
    Documents instead — use SHOpenFolderAndSelectItems / ShellExecuteW.
    """
    path = Path(filepath)
    if path.exists():
        abs_path = str(path.resolve())
        if _reveal_via_shell_api(abs_path):
            return
        # Fallback: quoted /select via ShellExecuteW (not CreateProcess argv)
        import ctypes

        rc = ctypes.windll.shell32.ShellExecuteW(  # type: ignore[attr-defined]
            None,
            "open",
            "explorer.exe",
            f'/select,"{abs_path}"',
            None,
            1,
        )
        if rc > 32:
            return
        open_folder(str(path.parent))
        return
    parent = path.parent
    if parent.exists():
        open_folder(str(parent))
        return
    raise FileNotFoundError(filepath)


def _reveal_via_shell_api(abs_path: str) -> bool:
    """Select *abs_path* in Explorer using PIDL APIs (Unicode-safe)."""
    import ctypes
    from ctypes import wintypes

    ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]
    shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
    shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.SHOpenFolderAndSelectItems.argtypes = [
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    shell32.SHOpenFolderAndSelectItems.restype = ctypes.HRESULT
    shell32.ILFree.argtypes = [ctypes.c_void_p]

    # Qt usually already initialized COM; ignore RPC_E_CHANGED_MODE / S_FALSE
    hr_init = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    need_uninit = hr_init in (0, 1)  # S_OK, S_FALSE

    pidl = shell32.ILCreateFromPathW(abs_path)
    if not pidl:
        if need_uninit:
            ole32.CoUninitialize()
        return False
    try:
        hr = int(shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0))
        return hr == 0
    except OSError:
        return False
    finally:
        shell32.ILFree(pidl)
        if need_uninit:
            ole32.CoUninitialize()


def open_folder(folderpath: str) -> None:
    path = Path(folderpath)
    if not path.exists():
        raise FileNotFoundError(folderpath)
    os.startfile(str(path))  # type: ignore[attr-defined]


def copy_text_to_clipboard_qt(text: str) -> None:
    from PySide6.QtGui import QGuiApplication

    clipboard = QGuiApplication.clipboard()
    if clipboard is not None:
        clipboard.setText(text)


def find_indexer_executable() -> Path | None:
    """Locate LocalSearchIndexer.exe near the running GUI binary (frozen only)."""
    if not getattr(sys, "frozen", False):
        return None

    exe_dir = Path(sys.executable).resolve().parent
    candidates = [
        exe_dir / "LocalSearchIndexer.exe",
        exe_dir.parent / "LocalSearchIndexer" / "LocalSearchIndexer.exe",
        exe_dir.parent / "LocalSearchIndexer.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def indexer_command(*, rebuild: bool = False, root_id: int | None = None, verbose: bool = False) -> list[str]:
    """Build argv to launch the indexer as a separate process."""
    if getattr(sys, "frozen", False):
        indexer_exe = find_indexer_executable()
        if indexer_exe is not None:
            args = [str(indexer_exe)]
        else:
            # Same binary with --indexer dispatch (handled in app.main)
            args = [sys.executable, "--indexer"]
    else:
        # Dev mode: always use the Python module (never a possibly broken dist exe)
        args = [sys.executable, "-m", "app.indexer.indexer"]

    args.append("--scan")
    if rebuild:
        args.append("--rebuild")
    if root_id is not None:
        args.extend(["--root", str(root_id)])
    if verbose:
        args.append("--verbose")
    return args


def start_indexer_process(
    *, rebuild: bool = False, root_id: int | None = None, verbose: bool = False
) -> subprocess.Popen:
    from app.core.config import get_project_root

    cmd = indexer_command(rebuild=rebuild, root_id=root_id, verbose=verbose)
    creationflags = 0
    if os.name == "nt":
        # DETACHED + no window: background indexer must not open a GUI console
        creationflags = (
            subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
            | subprocess.DETACHED_PROCESS  # type: ignore[attr-defined]
            | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
        )
    cwd = str(get_project_root())
    return subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=creationflags,
        cwd=cwd,
        close_fds=True,
    )


def gui_command(*, show: bool = True) -> list[str]:
    """Build argv to launch / raise the GUI without a console."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        gui_exe = exe_dir / "LocalSearch.exe"
        if not gui_exe.exists():
            gui_exe = Path(sys.executable)
        args = [str(gui_exe)]
    else:
        py = sys.executable
        if py.lower().endswith("python.exe"):
            candidate = Path(py).with_name("pythonw.exe")
            if candidate.exists():
                py = str(candidate)
        args = [py, "-m", "app.main"]
    if show:
        args.append("--show")
    return args


def start_gui_process(*, show: bool = True) -> subprocess.Popen:
    from app.core.config import get_project_root
    from app.update.pyi_env import env_for_independent_frozen

    cmd = gui_command(show=show)
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    return subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=creationflags,
        cwd=str(get_project_root()),
        close_fds=True,
        env=env_for_independent_frozen(),
    )


def agent_command() -> list[str]:
    """Build argv to launch the tray agent without a console."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        agent_exe = exe_dir / "LocalSearchAgent.exe"
        if not agent_exe.is_file():
            agent_exe = Path(sys.executable)
        return [str(agent_exe)]
    py = sys.executable
    if py.lower().endswith("python.exe"):
        candidate = Path(py).with_name("pythonw.exe")
        if candidate.exists():
            py = str(candidate)
    return [py, "-m", "app.agent"]


def start_agent_process() -> subprocess.Popen:
    from app.core.config import get_project_root
    from app.update.pyi_env import env_for_independent_frozen

    cmd = agent_command()
    creationflags = 0
    if os.name == "nt":
        creationflags = (
            subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
            | subprocess.DETACHED_PROCESS  # type: ignore[attr-defined]
            | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
        )
    return subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        env=env_for_independent_frozen(),
        creationflags=creationflags,
        cwd=str(get_project_root()),
        close_fds=True,
    )


def set_process_below_normal_priority() -> None:
    """Lower process priority for background agent / indexer."""
    if os.name != "nt":
        return
    try:
        import ctypes

        handle = ctypes.windll.kernel32.GetCurrentProcess()  # type: ignore[attr-defined]
        BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
        ctypes.windll.kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS)  # type: ignore[attr-defined]
    except Exception:
        pass


def run_elevated_cmd_script(script_path: Path, *, timeout_ms: int = 180_000) -> int:
    """
    Launch a .cmd/.bat with UAC via ShellExecuteExW(runas) and wait.

    Returns process exit code. Raises PermissionError if the user cancels UAC
    or ShellExecuteEx fails. Must NOT use CREATE_NO_WINDOW — that suppresses UAC.
    """
    if sys.platform != "win32":
        raise RuntimeError("Windows only")
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hKeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SW_HIDE = 0  # hide elevated cmd; UAC consent UI still appears
    WAIT_OBJECT_0 = 0
    WAIT_TIMEOUT = 258

    path = Path(script_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(path)

    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    info.fMask = SEE_MASK_NOCLOSEPROCESS
    info.hwnd = None
    info.lpVerb = "runas"
    info.lpFile = str(path)
    info.lpParameters = None
    info.lpDirectory = str(path.parent)
    info.nShow = SW_HIDE

    ok = ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info))  # type: ignore[attr-defined]
    if not ok:
        err = ctypes.GetLastError()
        # 1223 = ERROR_CANCELLED (user dismissed UAC)
        if err == 1223:
            raise PermissionError("UAC cancelled")
        raise OSError(f"ShellExecuteExW(runas) failed (err={err})")

    if not info.hProcess:
        return 0

    wait = ctypes.windll.kernel32.WaitForSingleObject(info.hProcess, timeout_ms)  # type: ignore[attr-defined]
    code = wintypes.DWORD(0)
    if wait == WAIT_OBJECT_0:
        ctypes.windll.kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))  # type: ignore[attr-defined]
    elif wait == WAIT_TIMEOUT:
        ctypes.windll.kernel32.TerminateProcess(info.hProcess, 1)  # type: ignore[attr-defined]
        ctypes.windll.kernel32.CloseHandle(info.hProcess)  # type: ignore[attr-defined]
        raise TimeoutError("Elevated command timed out")
    ctypes.windll.kernel32.CloseHandle(info.hProcess)  # type: ignore[attr-defined]
    return int(code.value)
