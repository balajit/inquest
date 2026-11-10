"""Render one JSON object per line. Fixed schema, unknown extras dropped."""

from __future__ import annotations

import datetime
import json
import logging as _stdlib_logging
import os
import sys
import traceback

from inquest.foundation.logging.core.fields import abbreviate_logger

_MAX_STACK_FRAMES = 50
_MAX_MESSAGE_CHARS = 2000

_TRUNCATION_MARK = "…[truncated]"


def _module_of(filename: str) -> str:
    """Dotted module path without environment roots. Never emits home dirs."""
    for root in (sys.prefix, os.getcwd()):
        if root and filename.startswith(root + os.sep):
            stem = filename[len(root) + 1 :]
            break
    else:
        stem = os.path.basename(filename)
    if stem.endswith(".py"):
        stem = stem[: -len(".py")]
    return stem.replace(os.sep, ".")


def _chain_stacks(exc: BaseException) -> list[traceback.FrameSummary]:
    """Oldest-cause-first frames across the cause chain. No values, ever."""
    chains: list[list[traceback.FrameSummary]] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if current.__traceback__ is not None:
            chains.append(list(traceback.extract_tb(current.__traceback__)))
        cause = current.__cause__
        if cause is not None:
            current = cause
        elif not current.__suppress_context__:
            current = current.__context__
        else:
            current = None
    ordered = [frame for chain in reversed(chains) for frame in chain]
    return ordered


def _render_stack(exc: BaseException) -> tuple[list[str], int]:
    """Innermost-last module:func:line list, capped. Source lines never render."""
    frames = _chain_stacks(exc)
    dropped = max(len(frames) - _MAX_STACK_FRAMES, 0)
    kept = frames[len(frames) - _MAX_STACK_FRAMES :] if dropped else frames
    rendered = [
        f"{_module_of(frame.filename)}:{frame.name or '?'}:{frame.lineno}" for frame in kept
    ]
    return rendered, dropped


def _render_message(exc: BaseException) -> str:
    """Verbatim exception text, bounded. Secrets are the caller's contract:

    the redaction decorator pre-scrubs its paths; everywhere else the text
    renders as-is into tenant-scoped logs by explicit decision, with
    pipeline-side rules out of scope for this layer.
    """
    text = str(exc)
    if len(text) > _MAX_MESSAGE_CHARS:
        return text[:_MAX_MESSAGE_CHARS] + _TRUNCATION_MARK
    return text


class StructuredJsonFormatter(_stdlib_logging.Formatter):
    """Fixed-schema JSON formatter with carrier and trace fields.

    Rendered keys, in order: timestamp, level, tenant_id, investigation_id,
    message, logger, function, line. Optional keys join only when set:
    correlation_id, trace_id, span_id when non-null; exc_type and exc_message
    when an exception is attached; exc_stack when non-empty;
    exc_frames_dropped when nonzero. Absent values are omitted, never
    rendered as null. Scope carriers lead so tenant and investigation sort
    and scan first; provenance (logger, function, line) and fault detail
    follow the message. The logger name is abbreviated to its last two
    segments; function and line come straight from the call site. Anything
    else on the record (payloads, secrets, PII) is dropped by construction.
    Exception text renders verbatim in exc_message by explicit decision
    (see _render_message); the stack renders frame coordinates only, never
    source lines or locals.
    """

    def format(self, record: _stdlib_logging.LogRecord) -> str:
        """Format the record as a single JSON line."""
        payload: dict[str, object] = {
            "timestamp": datetime.datetime.fromtimestamp(
                record.created, tz=datetime.UTC
            ).isoformat(),
            "level": record.levelname,
            "tenant_id": getattr(record, "tenant_id", None),
            "investigation_id": getattr(record, "investigation_id", None),
            "message": record.getMessage(),
            "logger": abbreviate_logger(record.name),
            "function": record.funcName,
            "line": record.lineno,
        }
        correlation_id = getattr(record, "correlation_id", None)
        if correlation_id is not None:
            payload["correlation_id"] = correlation_id
        trace_id = getattr(record, "trace_id", None)
        if trace_id is not None:
            payload["trace_id"] = trace_id
        span_id = getattr(record, "span_id", None)
        if span_id is not None:
            payload["span_id"] = span_id
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            payload["exc_type"] = type(exc).__name__
            payload["exc_message"] = _render_message(exc)
            stack, dropped = _render_stack(exc)
            if stack:
                payload["exc_stack"] = stack
            if dropped:
                payload["exc_frames_dropped"] = dropped
        return json.dumps(payload, separators=(",", ":"))
