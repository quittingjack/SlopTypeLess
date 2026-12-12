"""Windows startup (HKCU\\...\\Run) registry integration."""

from __future__ import annotations

import logging
from pathlib import Path
import sys
import winreg

from . import __app_name__

logger = logging.getLogger(__name__)

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_REG_NAME = __app_name__


def build_startup_command() -> str:
    """Build the command string used when Windows starts up (minimized to tray)."""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" --minimized'

    # Source execution: prefer pythonw.exe to avoid console window at logon
    py_exe = Path(sys.executable).resolve()
    pythonw = py_exe.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else py_exe

    project_root = Path(__file__).resolve().parent.parent
    run_pyw = project_root / "run.pyw"
    if run_pyw.exists():
        return f'"{launcher}" "{run_pyw}" --minimized'
    return f'"{launcher}" -m sloptypeless --minimized'


def is_autostart_enabled(reg_name: str = APP_REG_NAME) -> bool:
    """Check whether SlopTypeLess is currently registered to run at Windows logon."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY_PATH,
            0,
            winreg.KEY_READ,
        ) as key:
            value, _ = winreg.QueryValueEx(key, reg_name)
            return bool(value and str(value).strip())
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.warning("Failed to query autostart registry key: %s", exc)
        return False


def set_autostart_enabled(enabled: bool, reg_name: str = APP_REG_NAME) -> bool:
    """Enable or disable automatic startup via HKCU Run registry key."""
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        RUN_KEY_PATH,
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        if enabled:
            cmd = build_startup_command()
            winreg.SetValueEx(key, reg_name, 0, winreg.REG_SZ, cmd)
            logger.info("Enabled Windows autostart: %s", cmd)
            return True

        try:
            winreg.DeleteValue(key, reg_name)
            logger.info("Disabled Windows autostart")
        except FileNotFoundError:
            pass
        return False
