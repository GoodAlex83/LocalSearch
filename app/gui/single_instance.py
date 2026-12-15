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

# Keep mutex handle alive for process lifetime (prevent GC release).
_mutex_handle: Any = None

ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258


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


class SingleInstanceServer(QObject):
    """Listen for secondary instances asking to raise the main window."""

    show_requested = Signal()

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

    def _read(self, sock: QLocalSocket) -> None:
        data = bytes(sock.readAll())
        if SHOW_COMMAND.strip() in data or b"SHOW" in data:
            self.show_requested.emit()
        sock.disconnectFromServer()


def try_notify_existing_instance() -> bool:
    """
    If another GUI instance is running, send SHOW and return True.
    Return False if we should become the primary instance.
    """
    sock = QLocalSocket()
    sock.connectToServer(APP_SERVER_NAME)
    if not sock.waitForConnected(500):
        return False
    sock.write(SHOW_COMMAND)
    sock.flush()
    sock.waitForBytesWritten(500)
    sock.disconnectFromServer()
    return True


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
