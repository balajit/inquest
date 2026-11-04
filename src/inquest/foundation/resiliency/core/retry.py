"""Retry with jittered backoff over tenacity. Honors Retry-After, capped."""

from __future__ import annotations

import random
from collections.abc import Callable
from typing import ParamSpec, TypeVar

from tenacity import retry, retry_if_exception, stop_after_attempt
from tenacity.wait import wait_base

from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency.config import ResiliencyConfig
from inquest.foundation.resiliency.core.failures import classify, retry_after_s, retryable

P = ParamSpec("P")
T = TypeVar("T")

logger = get_logger(__name__)


class _CappedWait(wait_base):
    """Retry-After when present and valid, else exponential jitter."""

    def __init__(self, config: ResiliencyConfig) -> None:
        self._config = config

    def __call__(self, retry_state: object) -> float:
        attempt = getattr(retry_state, "attempt_number", 1) or 1
        outcome = getattr(retry_state, "outcome", None)
        exc: BaseException | None = None
        if outcome is not None:
            try:
                exc = outcome.exception()
            except Exception:
                exc = None
        hint = retry_after_s(exc, self._config.retry_after_cap_s) if exc is not None else None
        if hint is not None:
            return hint
        grown = min(
            self._config.base_delay_s * (2.0 ** (attempt - 1)),
            self._config.max_delay_s,
        )
        return grown + random.uniform(0.0, self._config.jitter_s)


def _warn_before_sleep(retry_state: object) -> None:
    """Log one line per scheduled retry. Attempt counts diagnose flaky providers."""
    attempt = getattr(retry_state, "attempt_number", "?")
    outcome = getattr(retry_state, "outcome", None)
    exc: BaseException | None = None
    if outcome is not None:
        try:
            exc = outcome.exception()
        except Exception:
            exc = None
    kind = classify(exc) if exc is not None else None
    logger.warning(
        "retry scheduled attempt=%s kind=%s error=%s",
        attempt,
        kind.value if kind is not None else "unknown",
        type(exc).__name__ if exc is not None else "unknown",
    )


def retry_typed(
    config: ResiliencyConfig | None = None,
) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Retry retryable failures with backoff. Auth and config errors pass through.

    Sync and async callables both supported; tenacity selects the path.
    """

    def _decorator(func: Callable[P, T]) -> Callable[P, T]:
        policy = config or ResiliencyConfig()
        return retry(
            stop=stop_after_attempt(policy.max_attempts),
            wait=_CappedWait(policy),
            retry=retry_if_exception(retryable),
            before_sleep=_warn_before_sleep,
            reraise=True,
        )(func)

    return _decorator
