"""One held file lock for an install directory.

The owner keeps the handle open. A second request fails while that handle
lives. The pid line is diagnostic; an empty or corrupt file is not an owner.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from app.update.slots import lock_path

_ERROR_SHARING_VIOLATION = 32
_ERROR_FILE_EXISTS = 80
_ERROR_ALREADY_EXISTS = 183


def read_lock_pid(text: str) -> int | None:
    """Return a positive pid, or None when the lock text is empty or corrupt."""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if not lines:
        return None
    try:
        pid = int(lines[0])
    except ValueError:
        return None
    return pid if pid > 0 else None


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _kernel32():
    import ctypes

    kernel = getattr(_kernel32, "_dll", None)
    if kernel is None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        kernel.CreateFileW.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        _kernel32._dll = kernel
    return kernel


def _win_open(path: Path, *, create: bool, write: bool) -> tuple[int | None, int]:
    import ctypes

    kernel = _kernel32()
    access = 0x80000000 | (0x40000000 if write else 0)
    share_read = 0x00000001
    disposition = 1 if create else 3  # CREATE_NEW or OPEN_EXISTING
    handle = kernel.CreateFileW(
        str(path),
        access,
        share_read,
        None,
        disposition,
        0x80,
        None,
    )
    err = ctypes.get_last_error()
    invalid = ctypes.c_void_p(-1).value
    if not handle or handle == invalid:
        return None, err
    return int(handle), 0


def write_open_blocked(path: Path) -> bool:
    """True when another process already holds the lock for writing."""
    if os.name != "nt" or not path.is_file():
        return False
    import ctypes

    handle, err = _win_open(path, create=False, write=True)
    if handle:
        _kernel32().CloseHandle(ctypes.c_void_p(handle))
        return False
    return err == _ERROR_SHARING_VIOLATION


def lock_owner_alive(root: Path) -> bool:
    path = lock_path(root)
    if not path.exists():
        return False
    if write_open_blocked(path):
        return True
    try:
        pid = read_lock_pid(path.read_text(encoding="utf-8"))
    except OSError:
        return True
    return _pid_alive(pid)


class InstallLock:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.path = lock_path(self.root)
        self._fd: int | None = None

    def acquire(self) -> "InstallLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            self._acquire_windows()
        else:
            self._acquire_posix()
        payload = f"{os.getpid()}\n{time.time()}\n".encode("utf-8")
        os.lseek(self._fd, 0, os.SEEK_SET)
        os.write(self._fd, payload)
        try:
            os.ftruncate(self._fd, len(payload))
        except OSError:
            pass
        return self

    def _acquire_windows(self) -> None:
        import msvcrt

        handle, err = _win_open(self.path, create=True, write=True)
        if handle is None and err in {_ERROR_FILE_EXISTS, _ERROR_ALREADY_EXISTS}:
            if write_open_blocked(self.path):
                raise RuntimeError("Оновлення вже триває")
            handle, err = _win_open(self.path, create=False, write=True)
        if handle is None:
            if err == _ERROR_SHARING_VIOLATION:
                raise RuntimeError("Оновлення вже триває")
            raise RuntimeError(f"Не вдалося взяти блокування оновлення (winerror {err})")
        self._fd = msvcrt.open_osfhandle(handle, os.O_RDWR)

    def _acquire_posix(self) -> None:
        import fcntl

        flags = os.O_CREAT | os.O_RDWR
        self._fd = os.open(str(self.path), flags, 0o644)
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(self._fd)
            self._fd = None
            raise RuntimeError("Оновлення вже триває") from exc

    def release(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass
