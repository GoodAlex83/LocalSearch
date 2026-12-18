"""HKCU Run key autostart for LocalSearchAgent."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "LocalSearchAgent"


def stable_agent_path() -> Path | None:
    """Root LocalSearchAgent.exe. A slot copy must not become the Run target."""
    if not getattr(sys, "frozen", False):
        return None
    from app.update.slots import install_root_from_exe

    root = install_root_from_exe(sys.executable)
    agent = root / "LocalSearchAgent.exe"
    return agent if agent.is_file() else None


def _agent_command() -> str:
    if getattr(sys, "frozen", False):
        agent = stable_agent_path()
        if agent is not None:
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


def _read_run_value() -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            current, _ = winreg.QueryValueEx(key, VALUE_NAME)
    except OSError:
        return None
    text = str(current or "").strip()
    return text or None


def autostart_points_at(install_root: Path) -> bool:
    current = _read_run_value()
    if not current:
        return False
    return os.path.normcase(str(install_root)) in os.path.normcase(current)


def autostart_points_at_this_copy() -> bool:
    agent = stable_agent_path()
    if agent is not None:
        return autostart_points_at(agent.parent)
    current = _read_run_value()
    return bool(current and "app.agent" in current.replace("/", "\\"))


def retarget_autostart_if_ours(install_root: Path | None = None) -> bool:
    """Point an existing Run value for this copy at the root agent.

    A missing value stays missing. Another install's command is left alone.
    """
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    agent = stable_agent_path()
    if agent is None:
        return False
    root = install_root or agent.parent
    current = _read_run_value()
    if not current or not autostart_points_at(root):
        return False
    desired = f'"{agent}"'
    if os.path.normcase(current) == os.path.normcase(desired):
        return False
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, desired)
    logger.info("Autostart retargeted to %s", desired)
    return True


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
