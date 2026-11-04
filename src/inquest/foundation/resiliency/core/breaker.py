"""Circuit breaker over pybreaker. Auth and config faults never trip it."""

from __future__ import annotations

from collections.abc import Callable
from typing import ParamSpec, TypeVar

import pybreaker
from pybreaker import CircuitBreaker

from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency.config import ResiliencyConfig
from inquest.foundation.resiliency.core.failures import (
    AuthFailedError,
    FailureKind,
    NotConfiguredError,
    ResiliencyError,
)

P = ParamSpec("P")
T = TypeVar("T")

logger = get_logger(__name__)


class Breaker:
    """Named breaker. Open circuits raise typed unavailable; auth passes through."""

    def __init__(self, name: str, config: ResiliencyConfig | None = None) -> None:
        policy = config or ResiliencyConfig()
        self._name = name
        self._breaker = CircuitBreaker(
            fail_max=policy.breaker_fail_max,
            reset_timeout=policy.breaker_reset_s,
            exclude=(AuthFailedError, NotConfiguredError),
            name=name,
        )

    @property
    def name(self) -> str:
        """Registry name."""
        return self._name

    def call(self, func: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Run the callable through the breaker with typed open-circuit errors."""
        try:
            return self._breaker.call(func, *args, **kwargs)
        except pybreaker.CircuitBreakerError as exc:
            logger.warning("breaker open name=%s", self._name, exc_info=True)
            raise ResiliencyError(FailureKind.UNAVAILABLE, f"breaker open: {self._name}") from exc


_BREAKERS: dict[str, Breaker] = {}


def get_breaker(name: str, config: ResiliencyConfig | None = None) -> Breaker:
    """Registry of named breakers. One breaker per name per process."""
    if name not in _BREAKERS:
        _BREAKERS[name] = Breaker(name, config)
        logger.info("breaker initialized name=%s", name)
    return _BREAKERS[name]
