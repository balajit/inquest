"""Bulkhead over stdlib semaphores. Bounds concurrency per named scope."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable
from typing import ParamSpec, TypeVar

from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency.config import ResiliencyConfig

logger = get_logger(__name__)

P = ParamSpec("P")
T = TypeVar("T")

_BULKHEADS: dict[str, asyncio.Semaphore] = {}


def get_bulkhead(name: str, config: ResiliencyConfig | None = None) -> asyncio.Semaphore:
    """Registry of named semaphores. One bulkhead per name per process."""
    if name not in _BULKHEADS:
        policy = config or ResiliencyConfig()
        _BULKHEADS[name] = asyncio.Semaphore(policy.bulkhead_limit)
        logger.info("bulkhead initialized name=%s limit=%d", name, policy.bulkhead_limit)
    return _BULKHEADS[name]


def bulkheaded(
    name: str, config: ResiliencyConfig | None = None
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Awaitable[T]]]:
    """Cap concurrent entries to the named bulkhead. Fail-open on semaphore error."""

    def _decorator(func: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        bulkhead = get_bulkhead(name, config)

        @functools.wraps(func)
        async def _wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            try:
                await bulkhead.acquire()
            except Exception:
                logger.warning(
                    "bulkhead acquire failed name=%s proceeding unguarded", name, exc_info=True
                )
                outcome: T = await func(*args, **kwargs)
                return outcome
            try:
                result: T = await func(*args, **kwargs)
            finally:
                bulkhead.release()
            return result

        return _wrapper

    return _decorator
