"""Unit tests for logging."""

from __future__ import annotations

import json
import logging as _stdlib_logging

import pytest

from inquest.foundation.context import scoped
from inquest.foundation.logging import (
    TRACE,
    LoggingConfig,
    StructuredJsonFormatter,
    abbreviate_logger,
    bounded,
    configure_logging,
    get_logger,
)


def _record(
    name: str = "inquest.test", msg: str = "hello", **extra: object
) -> _stdlib_logging.LogRecord:
    record = _stdlib_logging.LogRecord(name, _stdlib_logging.INFO, __file__, 1, msg, (), None)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_formatter_key_fields_lead_the_record() -> None:
    """Scope carriers sort first: timestamp, level, tenant, investigation,
    then message; provenance follows. Null carriers, trace ids, and fault
    fields are omitted, never rendered as null."""
    payload = json.loads(StructuredJsonFormatter().format(_record()))
    assert list(payload) == [
        "timestamp",
        "level",
        "tenant_id",
        "investigation_id",
        "message",
        "logger",
        "function",
        "line",
    ]


def test_formatter_optional_keys_join_when_set() -> None:
    """Correlation, trace, and fault keys appear only when set."""
    with scoped(tenant="t-1", investigation="i-1", correlation="c-1"):
        from inquest.foundation.logging.core.context_filter import ContextFilter

        record = _record()
        assert ContextFilter().filter(record)
        record.trace_id = "trace-1"
        record.span_id = "span-1"
        line = StructuredJsonFormatter().format(record)
    payload = json.loads(line)
    assert list(payload) == [
        "timestamp",
        "level",
        "tenant_id",
        "investigation_id",
        "message",
        "logger",
        "function",
        "line",
        "correlation_id",
        "trace_id",
        "span_id",
    ]
    assert payload["correlation_id"] == "c-1"


def test_formatter_renders_fixed_schema_with_carriers() -> None:
    """Carriers appear; unknown extras are dropped structurally."""
    with scoped(tenant="t-1", investigation="i-1", correlation="c-1"):
        from inquest.foundation.logging.core.context_filter import ContextFilter

        record = _record(secret_value="must-not-appear")
        assert ContextFilter().filter(record)
        line = StructuredJsonFormatter().format(record)
    payload = json.loads(line)
    assert (payload["tenant_id"], payload["investigation_id"], payload["correlation_id"]) == (
        "t-1",
        "i-1",
        "c-1",
    )
    assert payload["message"] == "hello"
    assert "secret_value" not in payload
    assert "trace_id" not in payload
    assert "span_id" not in payload


def test_formatter_renders_exception_type_message_and_stack() -> None:
    """Type quarantined in exc_type; message verbatim in exc_message by decision.

    The card number below renders on purpose: exception text is now logged by
    explicit decision (tenant-scoped logs, redaction decorator pre-scrubs its
    own paths). The human message field stays clean.
    """
    try:
        raise ValueError("card 4111-1111-1111-1111 declined")
    except ValueError:
        import sys

        record = _record()
        record.exc_info = sys.exc_info()
    line = StructuredJsonFormatter().format(record)
    payload = json.loads(line)
    assert payload["exc_type"] == "ValueError"
    assert payload["exc_message"] == "card 4111-1111-1111-1111 declined"
    assert "declined" not in payload["message"]
    assert isinstance(payload["exc_stack"], list)
    assert payload["exc_stack"]
    assert all("4111" not in frame for frame in payload["exc_stack"])
    assert "exc_frames_dropped" not in payload


def _raise_nested(depth: int) -> None:
    """Recurse to build a deep stack for the cap test."""
    if depth <= 0:
        raise RuntimeError("deep")
    _raise_nested(depth - 1)


def test_formatter_stack_is_bounded_innermost_kept() -> None:
    """Stacks cap at 50 frames keeping the raise site; dropped count recorded."""
    try:
        _raise_nested(80)
    except RuntimeError:
        import sys

        record = _record()
        record.exc_info = sys.exc_info()
    payload = json.loads(StructuredJsonFormatter().format(record))
    assert len(payload["exc_stack"]) == 50
    assert payload["exc_frames_dropped"] > 0
    assert "_raise_nested" in payload["exc_stack"][-1]


def test_formatter_stack_has_no_paths_or_source() -> None:
    """Frames carry module:func:line only; home dirs and source never render."""
    import os

    try:
        raise KeyError("missing")
    except KeyError:
        import sys

        record = _record()
        record.exc_info = sys.exc_info()
    payload = json.loads(StructuredJsonFormatter().format(record))
    assert payload["exc_stack"]
    for frame in payload["exc_stack"]:
        assert os.sep not in frame
        assert os.path.expanduser("~") not in frame
        parts = frame.split(":")
        assert len(parts) == 3 and parts[2].isdigit()


def test_formatter_no_exception_omits_fault_fields() -> None:
    """Records without exc_info omit fault keys instead of nulling them."""
    payload = json.loads(StructuredJsonFormatter().format(_record()))
    assert "exc_type" not in payload
    assert "exc_message" not in payload
    assert "exc_stack" not in payload
    assert "exc_frames_dropped" not in payload


def test_formatter_message_capped() -> None:
    """Exception text truncates with a marker instead of growing the line."""
    try:
        raise ValueError("x" * 3000)
    except ValueError:
        import sys

        record = _record()
        record.exc_info = sys.exc_info()
    payload = json.loads(StructuredJsonFormatter().format(record))
    assert payload["exc_message"].endswith("…[truncated]")
    assert len(payload["exc_message"]) <= 2000 + len("…[truncated]")


def test_formatter_walks_cause_chain() -> None:
    """Translating wrappers do not hide the original raise site."""
    try:
        try:
            raise OSError("down")
        except OSError as exc:
            raise RuntimeError("wrapped") from exc
    except RuntimeError:
        import sys

        record = _record()
        record.exc_info = sys.exc_info()
    payload = json.loads(StructuredJsonFormatter().format(record))
    assert payload["exc_type"] == "RuntimeError"
    assert any("test_formatter_walks_cause_chain" in frame for frame in payload["exc_stack"])


def test_factory_is_idempotent_and_scoped() -> None:
    """Repeat calls add no handlers and never touch root."""
    first = get_logger("inquest.wave1")
    second = get_logger("inquest.wave1")
    assert first is second
    assert len(first.handlers) == 2
    assert not first.propagate


def test_factory_mirrors_json_line_to_logs_dir() -> None:
    """Stdout plus file handlers share the JSON formatter; the line lands in logs/."""
    import uuid
    from logging.handlers import RotatingFileHandler
    from pathlib import Path

    marker = f"file-probe-{uuid.uuid4().hex}"
    logger = get_logger("inquest.wave1.file")
    logger.setLevel(_stdlib_logging.INFO)
    kinds = {type(handler) for handler in logger.handlers}
    assert _stdlib_logging.StreamHandler in kinds
    assert RotatingFileHandler in kinds
    logger.info("%s", marker)
    for handler in logger.handlers:
        handler.flush()
    lines = (Path.cwd() / "logs" / "inquest.log").read_text(encoding="utf-8").splitlines()
    payload = next(json.loads(line) for line in lines if marker in line)
    assert payload["message"] == marker


def test_configure_logging_applies_level() -> None:
    """Boot config sets the level on Inquest loggers."""
    get_logger("inquest.wave1.level")
    configure_logging(LoggingConfig(level="WARNING"))
    assert _stdlib_logging.getLogger("inquest.wave1.level").level == _stdlib_logging.WARNING
    configure_logging(LoggingConfig(level="INFO"))


@pytest.mark.parametrize(
    ("full", "short"),
    [
        ("inquest", "inquest"),
        ("inquest.bootstrap", "inquest.bootstrap"),
        ("inquest.code_intel.search", "i.code_intel.search"),
        ("inquest.profiles.model", "i.profiles.model"),
        ("inquest.code_intel.java.facts", "i.c.java.facts"),
        ("inquest.foundation.resiliency.breaker", "i.f.resiliency.breaker"),
    ],
)
def test_abbreviate_logger_keeps_last_two_segments(full: str, short: str) -> None:
    """Every leading segment shrinks to its first letter, always."""
    assert abbreviate_logger(full) == short


def test_formatter_emits_function_line_and_short_logger() -> None:
    """Package, method, and line ride the fixed schema, never the message."""
    record = _record(name="inquest.foundation.resiliency.breaker", msg="breaker open")
    record.funcName = "call"
    line = StructuredJsonFormatter().format(record)
    payload = json.loads(line)
    assert payload["logger"] == "i.f.resiliency.breaker"
    assert payload["function"] == "call"
    assert isinstance(payload["line"], int) and payload["line"] > 0
    assert "inquest.foundation" not in line


def test_bounded_truncates_long_lists() -> None:
    """Overflow renders as a count, never a flood."""
    assert bounded([]) == "[]"
    assert bounded(["a", "b"]) == "[a, b]"
    assert bounded(["a", "b", "c"], limit=2) == "[a, b] (+1 more)"


def test_trace_level_registered_and_gated() -> None:
    """TRACE sits below DEBUG, emits only when a logger opts in."""
    import io

    assert TRACE == 5
    assert _stdlib_logging.getLevelName(TRACE) == "TRACE"
    logger = get_logger("inquest.trace.probe")
    assert hasattr(logger, "trace")
    stream = io.StringIO()
    handler = _stdlib_logging.StreamHandler(stream)
    logger.addHandler(handler)
    try:
        logger.setLevel(_stdlib_logging.DEBUG)
        assert not logger.isEnabledFor(TRACE)
        logger.trace("door number detail")
        assert stream.getvalue() == ""
        logger.setLevel(TRACE)
        logger.trace("door number detail")
        assert "door number detail" in stream.getvalue()
    finally:
        logger.removeHandler(handler)
        configure_logging(LoggingConfig(level="INFO"))
