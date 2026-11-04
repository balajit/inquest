"""Elapsed-time measurement. Metrics only, fail-open."""

from __future__ import annotations

import functools
import inspect
import time
from collections.abc import Callable
from typing import ParamSpec, TypeVar

from inquest.foundation.telemetry.core.metrics import emit_counter

P = ParamSpec("P")
T = TypeVar("T")


def timed(operation: str | None = None) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Measure wall-clock seconds and emit a fail-open duration counter.

    Metric ``{operation}.elapsed_s`` records every call, including failures,
    then reraises. Never fails the call: metric backends are best-effort and
    emission errors are swallowed. Sync and async callables both supported.
    """

    def _decorator(func: Callable[P, T]) -> Callable[P, T]:
        name = operation or func.__qualname__
        metric = f"{name}.elapsed_s"

        def _record(metric_name: str, operation_name: str, started: float) -> None:
            """Emit one duration. Swallowed on backend errors; never fails the call."""
            try:
                emit_counter(metric_name, time.monotonic() - started, {"operation": operation_name})
            except Exception:
                pass

        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def _async_wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
                started = time.monotonic()
                try:
                    result: T = await func(*args, **kwargs)
                    return result
                finally:
                    _record(metric, name, started)

            return _async_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def _sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            started = time.monotonic()
            try:
                result: T = func(*args, **kwargs)
                return result
            finally:
                _record(metric, name, started)

        return _sync_wrapper

    return _decorator
