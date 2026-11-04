"""Tracing, attributes, metrics, and log enrichment. Fail-open throughout."""

from inquest.foundation.telemetry.core.attributes import SpanOutcome, safe_attributes
from inquest.foundation.telemetry.core.enrichment import TraceContextFilter, attach_trace_filter
from inquest.foundation.telemetry.core.metrics import emit_counter
from inquest.foundation.telemetry.core.timing import timed
from inquest.foundation.telemetry.core.tracing import traced

__all__ = [
    "SpanOutcome",
    "TraceContextFilter",
    "attach_trace_filter",
    "emit_counter",
    "safe_attributes",
    "timed",
    "traced",
]
