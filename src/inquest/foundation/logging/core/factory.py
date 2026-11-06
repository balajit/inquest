"""One-logger-per-module factory. Idempotent, no global basicConfig."""

from __future__ import annotations

import logging as _stdlib_logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import cast

from inquest.foundation.logging.config import LoggingConfig
from inquest.foundation.logging.core.context_filter import ContextFilter
from inquest.foundation.logging.core.formatter import StructuredJsonFormatter
from inquest.foundation.logging.core.levels import TracingLogger, ensure_trace_level

_HANDLER_ATTR = "_inquest_configured"

_file_handler: RotatingFileHandler | None = None
_file_attempted = False


def _shared_file_handler() -> RotatingFileHandler | None:
    """One rotating file handler per process. Fail-open: stdout survives."""
    global _file_handler, _file_attempted
    if _file_attempted:
        return _file_handler
    _file_attempted = True
    config = LoggingConfig()
    if not config.file_enabled:
        return None
    try:
        directory = Path.cwd() / config.file_dir
        directory.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            directory / config.file_name,
            maxBytes=config.file_max_bytes,
            backupCount=config.file_backup_count,
            encoding="utf-8",
        )
    except OSError:
        return None
    handler.setFormatter(StructuredJsonFormatter())
    _file_handler = handler
    return handler


def get_logger(name: str) -> TracingLogger:
    """Return the named logger with JSON stdout plus shared file handlers.

    Safe to call per module. Never touches the root logger.
    """
    ensure_trace_level()
    logger = cast("TracingLogger", _stdlib_logging.getLogger(name))
    if getattr(logger, _HANDLER_ATTR, False):
        return logger
    stream = _stdlib_logging.StreamHandler(sys.stdout)
    stream.setFormatter(StructuredJsonFormatter())
    logger.addHandler(stream)
    shared = _shared_file_handler()
    if shared is not None:
        logger.addHandler(shared)
    logger.addFilter(ContextFilter())
    logger.propagate = False
    setattr(logger, _HANDLER_ATTR, True)  # noqa: B010
    return logger


def configure_logging(config: LoggingConfig) -> None:
    """Apply level to existing Inquest loggers. Call once at boot."""
    level = _stdlib_logging.getLevelName(config.level.upper())
    if not isinstance(level, int):
        level = _stdlib_logging.INFO
    for name in list(_stdlib_logging.Logger.manager.loggerDict):
        if name == "inquest" or name.startswith("inquest."):
            _stdlib_logging.getLogger(name).setLevel(level)
    _stdlib_logging.getLogger("inquest").setLevel(level)
