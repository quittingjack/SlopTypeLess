"""Rotating file logging configuration for SlopTypeLess."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path

from . import __app_name__


def get_app_data_dir() -> Path:
    """Return the per-user AppData directory for SlopTypeLess."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        base = Path(appdata) / __app_name__
    else:
        base = Path.home() / f".{__app_name__.lower()}"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_log_file_path() -> Path:
    """Return the path to the main rotating log file."""
    return get_app_data_dir() / "sloptypeless.log"


def setup_logging(debug: bool = False) -> Path:
    """Configure rotating file logging (and optional console logging in debug mode)."""
    log_path = get_log_file_path()
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG if debug else logging.INFO)

    # Clear existing handlers on re-initialization
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    if debug:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        root_logger.addHandler(stream_handler)

    return log_path
