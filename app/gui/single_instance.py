"""Single-instance GUI coordination: Windows mutex + QLocalServer SHOW."""

from __future__ import annotations

import ctypes
import logging
import sys
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

logger = logging.getLogger(__name__)

APP_SERVER_NAME = "LocalSearchGuiSingleInstance"
MUTEX_NAME = "Local\\LocalSearchGuiSingleInstanceMutex"
SHOW_COMMAND = b"SHOW\n"
QUIT_COMMAND = b"QUIT\n"


def is_quit_command(data: bytes) -> bool:
    """QUIT asks this instance to exit. SHOW must not be treated as quit."""
    raw = bytes(data or b"")
    if b"SHOW" in raw:
        return False
    return b"QUIT" in raw

# Keep mutex handle alive for process lifetime (prevent GC release).
_mutex_handle: Any = None

WAIT_OBJECT_0 = 0


def acquire_gui_mutex() -> bool:
    """
    Acquire the OS-wide GUI mutex (pythonw and LocalSearch.exe share it).

    Returns True if this process is the primary GUI; False if another owns it.
    """
    global _mutex_handle
    if sys.platform != "win32":
        return True

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        logger.warning("CreateMutexW failed; allowing start")
        return True

    wait = kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0)
    if wait == WAIT_OBJECT_0:
        _mutex_handle = handle
        return True

    kernel32.CloseHandle(ctypes.c_void_p(handle))
    logger.info("Another LocalSearch GUI already holds the mutex")
    return False


def release_gui_mutex() -> None:
    """Release and close the GUI single-instance mutex owned by this process."""
    global _mutex_handle
    handle = _mutex_handle
    _mutex_handle = None
    if sys.platform != "win32" or not handle:
        return
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.ReleaseMutex(ctypes.c_void_p(handle))
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    except Exception:  # noqa: BLE001
        logger.debug("release_gui_mutex failed", exc_info=True)


def allow_set_foreground() -> None:
    """Allow another process to take focus (call from tray/hotkey owner)."""
    if sys.platform != "win32":
        return
    try:
        # ASFW_ANY = -1
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
    except Exception:
        logger.debug("AllowSetForegroundWindow failed", exc_info=True)


class SingleInstanceServer(QObject):
    """Listen for secondary instances asking to raise the main window."""

    show_requested = Signal()
    quit_requested = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_connection)

    def start(self) -> bool:
        # Safe only for the mutex owner: clear stale socket after a crash.
        QLocalServer.removeServer(APP_SERVER_NAME)
        ok = self._server.listen(APP_SERVER_NAME)
        if not ok:
            logger.warning("Single-instance server failed: %s", self._server.errorString())
        return ok

    def _on_connection(self) -> None:
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            if sock is None:
                continue
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(sock.deleteLater)
            # Data often arrives before readyRead is connected — read now too.
            if sock.bytesAvailable() > 0:
                self._read(sock)

    def _read(self, sock: QLocalSocket) -> None:
        data = bytes(sock.readAll())
        if not data:
            return
        if is_quit_command(data):
            logger.info("QUIT requested via single-instance socket")
            self.quit_requested.emit()
        elif SHOW_COMMAND.strip() in data or b"SHOW" in data:
            logger.info("SHOW requested via single-instance socket")
            self.show_requested.emit()
        sock.disconnectFromServer()


def try_notify_existing_instance() -> bool:
    """
    If another GUI instance is running, send SHOW and return True.
    Return False if we should become the primary instance.
    """
    allow_set_foreground()
    sock = QLocalSocket()
    sock.connectToServer(APP_SERVER_NAME)
    if not sock.waitForConnected(2000):
        return False
    n = sock.write(SHOW_COMMAND)
    sock.flush()
    if not sock.waitForBytesWritten(2000):
        logger.warning("SHOW write timed out")
    sock.disconnectFromServer()
    if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
        sock.waitForDisconnected(1000)
    # n can be -1 on error; treat successful connect+write attempt as notified
    # only when bytes were accepted.
    ok = n is not None and int(n) > 0
    if ok:
        logger.info("Notified existing GUI instance to show")
    return ok


def ensure_single_gui_instance() -> bool:
    """
    Ensure only one GUI runs (frozen exe and python -m app.main).

    Returns True if this process should continue as primary.
    Returns False if another instance was notified / already owns the mutex.
    """
    if try_notify_existing_instance():
        return False

    if not acquire_gui_mutex():
        # Race: primary started between notify and mutex — ask again, then exit.
        try_notify_existing_instance()
        return False

    return True
