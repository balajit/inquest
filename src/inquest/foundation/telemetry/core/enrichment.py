"""Bridge trace context into log records. Owned by telemetry, rendered by logging."""

from __future__ import annotations

import logging as _stdlib_logging

from opentelemetry import trace


class TraceContextFilter(_stdlib_logging.Filter):
    """Set trace_id and span_id from the current span. Invalid stays None."""

    def filter(self, record: _stdlib_logging.LogRecord) -> bool:
        """Enrich the record in place. Always returns True, never raises."""
        try:
            ctx = trace.get_current_span().get_span_context()
            if ctx.is_valid:
                record.trace_id = f"{ctx.trace_id:032x}"
                record.span_id = f"{ctx.span_id:016x}"
            else:
                record.trace_id = None
                record.span_id = None
        except Exception:
            record.trace_id = None
            record.span_id = None
        return True


def attach_trace_filter(logger: _stdlib_logging.Logger) -> _stdlib_logging.Logger:
    """Install the trace filter once. Idempotent per logger."""
    if not any(isinstance(f, TraceContextFilter) for f in logger.filters):
        logger.addFilter(TraceContextFilter())
    return logger
