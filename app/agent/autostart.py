"""HKCU Run key autostart for LocalSearchAgent."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "LocalSearchAgent"


def _agent_command() -> str:
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        agent = exe_dir / "LocalSearchAgent.exe"
        if agent.exists():
            return f'"{agent}"'
        return f'"{sys.executable}" --agent'
    # Prefer pythonw
    py = Path(sys.executable)
    if py.name.lower() == "python.exe":
        pyw = py.with_name("pythonw.exe")
        if pyw.exists():
            py = pyw
    from app.core.config import get_project_root

    root = get_project_root()
    return f'"{py}" -m app.agent'


def is_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, VALUE_NAME)
            return True
    except OSError:
        return False


def enable_autostart() -> None:
    if sys.platform != "win32":
        raise RuntimeError("Autostart is only supported on Windows")
    import winreg

    cmd = _agent_command()
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, cmd)
    logger.info("Autostart enabled: %s", cmd)


def disable_autostart() -> None:
    if sys.platform != "win32":
        return
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, VALUE_NAME)
        logger.info("Autostart disabled")
    except FileNotFoundError:
        pass
    except OSError:
        logger.debug("Autostart disable failed", exc_info=True)
