"""Application entry point with Windows DPI awareness and single-instance mutex."""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import logging
import sys
from typing import Optional

from . import __app_name__, __version__
from .app import SlopTypeLessApp
from .config import load_config
from .logging_setup import setup_logging

logger = logging.getLogger(__name__)

ERROR_ALREADY_EXISTS = 183
MB_OK = 0x00000000
MB_ICONINFORMATION = 0x00000040
MB_ICONERROR = 0x00000010
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
user32.MessageBoxW.restype = ctypes.c_int


def _enable_dpi_awareness() -> None:
    """Enable sharp per-monitor DPI scaling for Tk windows on Windows 10/11."""
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return
    except Exception:
        pass
    try:
        shcore = ctypes.WinDLL("shcore")
        shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


def _show_message_box(title: str, message: str, icon: int = MB_ICONINFORMATION) -> None:
    try:
        user32.MessageBoxW(None, message, title, MB_OK | icon)
    except Exception:
        pass


class SingleInstanceGuard:
    """Ensures only one SlopTypeLess background instance runs per user session."""

    def __init__(self, mutex_name: str = "Local\\SlopTypeLess_SingleInstance_Mutex") -> None:
        self._mutex_name = mutex_name
        self._handle: Optional[int] = None

    def acquire(self) -> bool:
        handle = kernel32.CreateMutexW(None, False, self._mutex_name)
        if not handle:
            return True
        last_err = ctypes.get_last_error()
        if last_err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        self._handle = int(handle)
        return True

    def release(self) -> None:
        if self._handle:
            kernel32.CloseHandle(self._handle)
            self._handle = None


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog=__app_name__,
        description="Windows 背景語音口述輸入工具 (Push-to-Talk)",
    )
    parser.add_argument("--debug", action="store_true", help="啟用除錯記錄與主控台輸出")
    parser.add_argument("--minimized", action="store_true", help="啟動時直接常駐於系統匣，不開啟主視窗")
    parser.add_argument("--version", action="version", version=f"{__app_name__} {__version__}")
    args = parser.parse_args(argv)

    _enable_dpi_awareness()
    setup_logging(debug=args.debug)

    guard = SingleInstanceGuard()
    if not guard.acquire():
        logger.info("Another instance of %s is already running", __app_name__)
        _show_message_box(
            __app_name__,
            f"{__app_name__} 已在背景執行中，請檢查 Windows 右下角系統匣圖示。",
            MB_ICONINFORMATION,
        )
        return 0

    try:
        try:
            config, config_path = load_config(create_if_missing=True)
        except Exception as exc:
            logger.exception("Failed to load initial configuration")
            _show_message_box(
                f"{__app_name__} 設定錯誤",
                f"讀取設定檔失敗：\n{exc}\n\n請修正設定檔後重新啟動。",
                MB_ICONERROR,
            )
            return 1

        app = SlopTypeLessApp(
            config=config,
            config_path=config_path,
            start_minimized=args.minimized,
        )
        app.run()
        return 0
    except Exception as exc:
        logger.exception("Fatal error in %s", __app_name__)
        _show_message_box(
            f"{__app_name__} 啟動失敗",
            f"程式發生未預期錯誤：\n{exc}",
            MB_ICONERROR,
        )
        return 1
    finally:
        guard.release()


if __name__ == "__main__":
    sys.exit(main())
