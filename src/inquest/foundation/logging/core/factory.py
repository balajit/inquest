"""One-logger-per-module factory. Idempotent, no global basicConfig."""

from __future__ import annotations

import logging as _stdlib_logging
import sys
from typing import cast

from inquest.foundation.logging.config import LoggingConfig
from inquest.foundation.logging.core.context_filter import ContextFilter
from inquest.foundation.logging.core.formatter import StructuredJsonFormatter
from inquest.foundation.logging.core.levels import TracingLogger, ensure_trace_level

_HANDLER_ATTR = "_inquest_configured"


def get_logger(name: str) -> TracingLogger:
    """Return the named logger with exactly one JSON handler and carrier filter.

    Safe to call per module. Never touches the root logger.
    """
    ensure_trace_level()
    logger = cast("TracingLogger", _stdlib_logging.getLogger(name))
    if getattr(logger, _HANDLER_ATTR, False):
        return logger
    handler = _stdlib_logging.StreamHandler(sys.stdout)
    handler.setFormatter(StructuredJsonFormatter())
    logger.addHandler(handler)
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
