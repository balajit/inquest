"""Logging: structured JSON line logger with carrier enrichment."""

from inquest.foundation.logging.config import LoggingConfig
from inquest.foundation.logging.core.context_filter import ContextFilter
from inquest.foundation.logging.core.factory import configure_logging, get_logger
from inquest.foundation.logging.core.fields import abbreviate_logger, bounded
from inquest.foundation.logging.core.formatter import StructuredJsonFormatter
from inquest.foundation.logging.core.levels import TRACE, TracingLogger, ensure_trace_level

__all__ = [
    "ContextFilter",
    "LoggingConfig",
    "StructuredJsonFormatter",
    "TRACE",
    "TracingLogger",
    "abbreviate_logger",
    "bounded",
    "configure_logging",
    "ensure_trace_level",
    "get_logger",
]
