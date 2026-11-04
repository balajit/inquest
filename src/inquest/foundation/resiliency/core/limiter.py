"""Async rate limiting over aiolimiter. Sync callers use the async bridge.

Loop affinity: aiolimiter binds lazily to the running loop and recovers
best-effort when reused across loops. The runtime uses one loop, so the
process-global registry is safe; tests exercise sequential-loop reuse.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import ParamSpec, TypeVar

from aiolimiter import AsyncLimiter

from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency.config import ResiliencyConfig

logger = get_logger(__name__)

P = ParamSpec("P")
T = TypeVar("T")

_LIMITERS: dict[str, AsyncLimiter] = {}


def get_limiter(name: str, config: ResiliencyConfig | None = None) -> AsyncLimiter:
    """Registry of named limiters. One limiter per name per process."""
    if name not in _LIMITERS:
        policy = config or ResiliencyConfig()
        _LIMITERS[name] = AsyncLimiter(policy.limiter_max_rate, policy.limiter_period_s)
        logger.info(
            "limiter initialized name=%s max_rate=%s period_s=%s",
            name,
            policy.limiter_max_rate,
            policy.limiter_period_s,
        )
    return _LIMITERS[name]


def rate_limited(
    name: str, config: ResiliencyConfig | None = None
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Awaitable[T]]]:
    """Acquire the named limiter before each async call. Fail-open on limiter error."""

    def _decorator(func: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        limiter = get_limiter(name, config)

        @functools.wraps(func)
        async def _wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            try:
                await limiter.acquire()
            except Exception:
                logger.warning(
                    "limiter acquire failed name=%s proceeding unguarded", name, exc_info=True
                )
            result: T = await func(*args, **kwargs)
            return result

        return _wrapper

    return _decorator
