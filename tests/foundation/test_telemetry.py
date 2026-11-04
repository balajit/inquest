"""Unit tests for the telemetry skeleton."""

from __future__ import annotations

import asyncio
import logging as _stdlib_logging
from typing import Literal

import pytest

from inquest.foundation.context import scoped
from inquest.foundation.telemetry import (
    SpanOutcome,
    TelemetryConfig,
    attach_trace_filter,
    emit_counter,
    safe_attributes,
    traced,
)


def test_config_defaults() -> None:
    """Telemetry is enabled with the service name by default."""
    config = TelemetryConfig()
    assert config.service_name == "inquest"
    assert config.enabled is True


def test_safe_attributes_keeps_closed_vocabulary() -> None:
    """Bools, numbers, short strings, and enums pass; the rest drop."""

    class _Other:
        pass

    cleaned = safe_attributes(
        {
            "ok": True,
            "count": 3,
            "ratio": 0.5,
            "name": "worker",
            "outcome": SpanOutcome.SUCCESS,
            "nothing": None,
            "items": [1, 2],
            "obj": _Other(),
        }
    )
    assert cleaned == {"ok": True, "count": 3, "ratio": 0.5, "name": "worker", "outcome": "success"}


def test_safe_attributes_truncates_long_strings() -> None:
    """Overlong strings truncate instead of carrying raw digests."""
    cleaned = safe_attributes({"digest": "a" * 300})
    assert cleaned["digest"] == "a" * 256


def test_traced_sync_preserves_result_and_scope() -> None:
    """Decorator is transparent to return values inside a scope."""

    @traced("wave1.op")
    def _add(left: int, right: int) -> int:
        return left + right

    with scoped(tenant="t-1"):
        assert _add(2, 3) == 5


def test_traced_async_preserves_result() -> None:
    """Async callables keep their result through the span."""

    @traced()
    async def _fetch() -> str:
        return "row"

    assert asyncio.run(_fetch()) == "row"


def test_traced_reraises_and_records() -> None:
    """Function exceptions propagate to the caller."""

    @traced("wave1.fail")
    def _boom() -> None:
        raise RuntimeError("nope")

    with pytest.raises(RuntimeError, match="nope"):
        _boom()


def test_traced_fail_open_when_tracer_broken(monkeypatch: pytest.MonkeyPatch) -> None:
    """A broken tracer never breaks the wrapped function."""
    from opentelemetry import trace as otel_trace

    def _raise_tracer(_name: str) -> object:
        raise RuntimeError("tracer down")

    monkeypatch.setattr(otel_trace, "get_tracer", _raise_tracer)

    @traced("wave1.degraded")
    def _ping() -> str:
        return "pong"

    assert _ping() == "pong"


def test_emit_counter_never_raises() -> None:
    """Metrics are additive and fail-open."""
    emit_counter("inquest.wave1.probe", 1.0, {"ok": True})


def test_trace_filter_sets_none_without_provider() -> None:
    """No SDK configured means None ids, never a crash."""
    from inquest.foundation.telemetry import TraceContextFilter

    logger = _stdlib_logging.getLogger("inquest.wave1.trace")
    attach_trace_filter(logger)
    attach_trace_filter(logger)
    record = _stdlib_logging.LogRecord("inquest.wave1.trace", 20, __file__, 1, "m", (), None)
    assert TraceContextFilter().filter(record)
    assert getattr(record, "trace_id", None) is None
    assert getattr(record, "span_id", None) is None


class _RecordingSpan:
    """Test span capturing attributes. Satisfies the used tracer surface."""

    def __init__(self) -> None:
        self.attributes: dict[str, object] = {}
        self.status: object = None
        self.exceptions: list[BaseException] = []

    def set_attributes(self, attrs: dict[str, object]) -> None:
        """Merge attributes."""
        self.attributes.update(attrs)

    def set_status(self, status: object) -> None:
        """Record status."""
        self.status = status

    def record_exception(self, exc: BaseException) -> None:
        """Record exceptions."""
        self.exceptions.append(exc)

    def __enter__(self) -> _RecordingSpan:
        return self

    def __exit__(self, *args: object) -> Literal[False]:
        """Never suppress."""
        return False


class _RecordingTracer:
    """Test tracer returning recording spans."""

    def __init__(self) -> None:
        self.spans: list[_RecordingSpan] = []

    def start_as_current_span(self, name: str) -> _RecordingSpan:
        """Open a recording span."""
        _ = name
        span = _RecordingSpan()
        self.spans.append(span)
        return span


@pytest.fixture
def _recorder(monkeypatch: pytest.MonkeyPatch) -> _RecordingTracer:
    """Route get_tracer to a recording tracer."""
    from opentelemetry import trace as otel_trace

    recorder = _RecordingTracer()
    monkeypatch.setattr(otel_trace, "get_tracer", lambda _name: recorder)
    return recorder


def test_traced_scope_attributes_read_at_call_time(_recorder: _RecordingTracer) -> None:
    """Same function reports each call's scope, not the decoration scope."""

    @traced("wave4.scope")
    def _work() -> str:
        return "done"

    assert _work() == "done"
    assert _recorder.spans[-1].attributes["tenant.present"] is False
    with scoped(tenant="t-9", correlation="c-9"):
        assert _work() == "done"
    in_scope, out_scope = _recorder.spans[-1].attributes, _recorder.spans[0].attributes
    assert in_scope["tenant.present"] is True
    assert in_scope["correlation.present"] is True
    assert out_scope["tenant.present"] is False
    assert out_scope["correlation.present"] is False
    assert "t-9" not in str(in_scope.values())


def test_traced_static_attributes_and_outcome(_recorder: _RecordingTracer) -> None:
    """Decoration attrs ride every call; outcome marks success."""

    @traced("wave4.static", attributes={"queue": "probe", "shard": 3})
    def _work() -> str:
        return "done"

    _work()
    attrs = _recorder.spans[-1].attributes
    assert attrs["queue"] == "probe"
    assert attrs["shard"] == 3
    assert attrs["outcome"] == "success"
