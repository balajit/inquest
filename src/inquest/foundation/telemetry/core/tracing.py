"""Span helper and traced decorator. OTel API only, fail-open."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import ParamSpec, TypeVar

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from inquest.foundation.context import correlation_id, investigation_id, tenant_id
from inquest.foundation.telemetry.core.attributes import SpanOutcome, safe_attributes

P = ParamSpec("P")
T = TypeVar("T")

_TRACER_NAME = "inquest"


def _scope_attributes() -> dict[str, bool]:
    """Presence-only scope flags. Raw ids never become span attributes."""
    return {
        "tenant.present": tenant_id() is not None,
        "investigation.present": investigation_id() is not None,
        "correlation.present": correlation_id() is not None,
    }


def traced(
    span_name: str | None = None,
    attributes: dict[str, bool | str | int | float] | None = None,
) -> Callable[
    [
        Callable[P, T],
    ],
    Callable[P, T],
]:
    """Trace sync and async callables with a closed attribute vocabulary.

    Fail-open: if the tracer raises, the wrapped function still runs
    without a span. Exceptions in the function record an error status
    and rereraise.
    """

    def _decorator(func: Callable[P, T]) -> Callable[P, T]:
        name = span_name or func.__qualname__
        static_attrs = safe_attributes(dict(attributes or {}))

        def _call_attributes() -> dict[str, bool | str | int | float]:
            """Static attrs plus scope presence read at call time, never decoration."""
            merged: dict[str, bool | str | int | float] = dict(static_attrs)
            merged.update(_scope_attributes())
            return merged

        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def _async_wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
                try:
                    tracer = trace.get_tracer(_TRACER_NAME)
                    span_cm = tracer.start_as_current_span(name)
                except Exception:
                    fallback_async: T = await func(*args, **kwargs)
                    return fallback_async
                with span_cm as span:
                    span.set_attributes(_call_attributes())
                    try:
                        async_result: T = await func(*args, **kwargs)
                    except Exception as exc:
                        span.set_attributes(safe_attributes({"outcome": SpanOutcome.ERROR}))
                        span.set_status(Status(StatusCode.ERROR, str(type(exc).__name__)))
                        span.record_exception(exc)
                        raise
                    span.set_attributes(safe_attributes({"outcome": SpanOutcome.SUCCESS}))
                    return async_result

            return _async_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def _sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            try:
                tracer = trace.get_tracer(_TRACER_NAME)
                span_cm = tracer.start_as_current_span(name)
            except Exception:
                fallback_sync: T = func(*args, **kwargs)
                return fallback_sync
            with span_cm as span:
                span.set_attributes(_call_attributes())
                try:
                    sync_result: T = func(*args, **kwargs)
                except Exception as exc:
                    span.set_attributes(safe_attributes({"outcome": SpanOutcome.ERROR}))
                    span.set_status(Status(StatusCode.ERROR, str(type(exc).__name__)))
                    span.record_exception(exc)
                    raise
                span.set_attributes(safe_attributes({"outcome": SpanOutcome.SUCCESS}))
                return sync_result

        return _sync_wrapper

    return _decorator
