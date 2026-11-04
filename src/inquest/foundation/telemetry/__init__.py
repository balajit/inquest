"""Telemetry: OTel-API-only spans and fail-open metrics."""

from inquest.foundation.telemetry.config import TelemetryConfig
from inquest.foundation.telemetry.core.attributes import SpanOutcome, safe_attributes
from inquest.foundation.telemetry.core.enrichment import TraceContextFilter, attach_trace_filter
from inquest.foundation.telemetry.core.metrics import emit_counter
from inquest.foundation.telemetry.core.timing import timed
from inquest.foundation.telemetry.core.tracing import traced

__all__ = [
    "SpanOutcome",
    "TelemetryConfig",
    "TraceContextFilter",
    "attach_trace_filter",
    "emit_counter",
    "safe_attributes",
    "timed",
    "traced",
]
