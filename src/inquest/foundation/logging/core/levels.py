"""TRACE level below DEBUG. Off unless a logger opts in."""

from __future__ import annotations

import logging as _stdlib_logging

TRACE = 5
_LEVEL_NAME = "TRACE"
_INSTALLED_ATTR = "_inquest_trace_installed"


class TracingLogger(_stdlib_logging.Logger):
    """Logger with a trace method for door-number detail. Off by default."""

    def trace(self, message: object, *args: object) -> None:
        """Log at TRACE when enabled. Dropped silently when the level is off."""
        self.log(TRACE, message, *args)


def ensure_trace_level() -> None:
    """Register the TRACE name and logger class. Idempotent."""
    _stdlib_logging.addLevelName(TRACE, _LEVEL_NAME)
    if getattr(_stdlib_logging, _INSTALLED_ATTR, False):
        return
    _stdlib_logging.setLoggerClass(TracingLogger)
    setattr(_stdlib_logging, _INSTALLED_ATTR, True)
