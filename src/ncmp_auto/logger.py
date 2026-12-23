"""Logging utilities configured for Beijing time (UTC+8) and Windows UTF-8 safety."""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import LoggingConfig

CST = timezone(timedelta(hours=8))


def ensure_utf8_stdio() -> None:
    """Ensure stdout/stderr handle UTF-8 cleanly on Windows PowerShell."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


class _CSTFormatter(logging.Formatter):
    """Logging formatter emitting timestamps in Beijing time (UTC+8)."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=CST)
        if datefmt:
            return dt.strftime(datefmt)
        return dt.strftime("%Y-%m-%d %H:%M:%S")


def setup_logging(cfg: LoggingConfig, debug: bool = False) -> logging.Logger:
    """Configure rotating file + stdout console logger and return the package root logger."""
    ensure_utf8_stdio()
    level_name = "DEBUG" if debug else (cfg.level or "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)

    logger = logging.getLogger("ncmp_auto")
    logger.setLevel(level)
    logger.propagate = False

    # Clear existing handlers so repeated CLI/test invocations don't duplicate output.
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)

    formatter = _CSTFormatter("[%(asctime)s] [%(levelname)s] %(name)s: %(message)s")

    # Under pythonw.exe on Windows, sys.stdout is None; skip console handler cleanly.
    if sys.stdout is not None:
        console_handler = logging.StreamHandler(stream=sys.stdout)
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    log_dir = Path(cfg.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / cfg.log_file
    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=max(int(cfg.max_bytes), 65536),
        backupCount=max(int(cfg.backup_count), 1),
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return logger
