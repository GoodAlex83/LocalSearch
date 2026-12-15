"""WinAPI global hotkey via a hidden Qt widget + nativeEvent."""

from __future__ import annotations

import ctypes
import logging
import re
from ctypes import wintypes
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QWidget

logger = logging.getLogger("localsearch.agent.hotkeys")

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

FALLBACK_HOTKEYS = (
    "Ctrl+Shift+Space",
    "Ctrl+Alt+K",
    "Ctrl+Shift+F",
    "Alt+Shift+Space",
)

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL

_VK_MAP = {
    "space": 0x20,
    "tab": 0x09,
    "escape": 0x1B,
    "esc": 0x1B,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
}


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    """Parse 'Ctrl+Shift+Space' into (modifiers, vk)."""
    if not spec or not spec.strip():
        return None
    parts = [p.strip().lower() for p in re.split(r"[+]", spec) if p.strip()]
    if not parts:
        return None
    key = parts[-1]
    mods = 0
    for p in parts[:-1]:
        if p in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif p == "alt":
            mods |= MOD_ALT
        elif p == "shift":
            mods |= MOD_SHIFT
        elif p in ("win", "meta", "cmd"):
            mods |= MOD_WIN
        else:
            logger.warning("Unknown hotkey modifier: %s", p)
            return None

    if key in _VK_MAP:
        vk = _VK_MAP[key]
    elif len(key) == 1:
        vk = ord(key.upper())
    else:
        logger.warning("Unknown hotkey key: %s", key)
        return None
    return mods, vk


def _try_register(hwnd: int, hotkey_id: int, mods: int, vk: int) -> tuple[bool, int]:
    handle = wintypes.HWND(hwnd)
    ctypes.set_last_error(0)
    ok = bool(user32.RegisterHotKey(handle, hotkey_id, mods | MOD_NOREPEAT, vk))
    err = ctypes.get_last_error()
    if not ok:
        ctypes.set_last_error(0)
        ok = bool(user32.RegisterHotKey(handle, hotkey_id, mods, vk))
        err = ctypes.get_last_error()
    return ok, err


class _HotkeyWindow(QWidget):
    """Invisible window that owns RegisterHotKey and receives WM_HOTKEY."""

    activated = Signal()

    def __init__(self, hotkey_id: int) -> None:
        super().__init__(None)
        self.hotkey_id = hotkey_id
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnBottomHint
        )
        self.resize(1, 1)
        self.show()  # force native HWND creation
        self.hide()

    def nativeEvent(self, eventType, message):  # noqa: N802
        try:
            addr = int(message)
            msg = ctypes.cast(addr, ctypes.POINTER(wintypes.MSG)).contents
        except (TypeError, ValueError, ctypes.ArgumentError):
            return False
        if msg.message == WM_HOTKEY and int(msg.wParam) == self.hotkey_id:
            self.activated.emit()
            return True, 0
        return False, 0


class GlobalHotkey:
    """Register a global hotkey delivered through a hidden Qt HWND."""

    def __init__(self, hotkey_id: int = 1) -> None:
        self.hotkey_id = hotkey_id
        self._registered = False
        self._callback: Callable[[], None] | None = None
        self._window: _HotkeyWindow | None = None
        self.active_spec: str | None = None

    def register(self, spec: str, callback: Callable[[], None]) -> bool:
        self.unregister()
        self._window = _HotkeyWindow(self.hotkey_id)
        self._callback = callback
        self._window.activated.connect(self._on_activated)
        hwnd = int(self._window.winId())

        candidates: list[str] = []
        if spec and spec.strip():
            candidates.append(spec.strip())
        for fb in FALLBACK_HOTKEYS:
            if fb.lower() not in {c.lower() for c in candidates}:
                candidates.append(fb)

        last_err = 0
        failed_primary_err = 0
        for i, candidate in enumerate(candidates):
            parsed = parse_hotkey(candidate)
            if not parsed:
                continue
            mods, vk = parsed
            ok, err = _try_register(hwnd, self.hotkey_id, mods, vk)
            last_err = err
            if ok:
                self._registered = True
                self.active_spec = candidate
                if i > 0:
                    logger.warning(
                        "Hotkey %s unavailable (err=%s); using %s",
                        spec,
                        failed_primary_err or last_err,
                        candidate,
                    )
                else:
                    logger.info("Registered global hotkey: %s", candidate)
                return True
            if i == 0:
                failed_primary_err = err
            logger.debug("RegisterHotKey failed for %s (err=%s)", candidate, err)

        logger.error(
            "RegisterHotKey failed for %s and fallbacks (last_err=%s)",
            spec,
            last_err,
        )
        self.unregister()
        return False

    def _on_activated(self) -> None:
        logger.info("Hotkey pressed: %s", self.active_spec)
        if self._callback:
            try:
                self._callback()
            except Exception:
                logger.exception("Hotkey callback failed")

    def unregister(self) -> None:
        if self._registered and self._window is not None:
            try:
                user32.UnregisterHotKey(wintypes.HWND(int(self._window.winId())), self.hotkey_id)
            except Exception:
                logger.debug("UnregisterHotKey failed", exc_info=True)
            self._registered = False
        if self._window is not None:
            self._window.activated.disconnect(self._on_activated)
            self._window.deleteLater()
            self._window = None
        self._callback = None
        self.active_spec = None

    def poll(self) -> None:
        """No-op: delivery is via QWidget.nativeEvent."""
        return
