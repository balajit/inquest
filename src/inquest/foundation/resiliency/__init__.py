"""Resiliency: typed failures with standard-library-backed policies."""

from inquest.foundation.resiliency.config import ResiliencyConfig
from inquest.foundation.resiliency.core.breaker import Breaker, get_breaker
from inquest.foundation.resiliency.core.bulkhead import bulkheaded, get_bulkhead
from inquest.foundation.resiliency.core.failures import (
    RETRYABLE_KINDS,
    AuthFailedError,
    FailureKind,
    NotConfiguredError,
    ResiliencyError,
    classify,
    retry_after_s,
    retryable,
)
from inquest.foundation.resiliency.core.limiter import get_limiter, rate_limited
from inquest.foundation.resiliency.core.miss import Miss, MissReason, is_miss
from inquest.foundation.resiliency.core.retry import retry_typed

__all__ = [
    "RETRYABLE_KINDS",
    "AuthFailedError",
    "Breaker",
    "FailureKind",
    "Miss",
    "MissReason",
    "NotConfiguredError",
    "ResiliencyConfig",
    "ResiliencyError",
    "bulkheaded",
    "classify",
    "get_breaker",
    "get_bulkhead",
    "get_limiter",
    "is_miss",
    "rate_limited",
    "retry_after_s",
    "retry_typed",
    "retryable",
]
