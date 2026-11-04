"""Typed failure taxonomy. Names only in messages; values never logged."""

from __future__ import annotations

from enum import StrEnum


class FailureKind(StrEnum):
    """Closed failure vocabulary. Absence of data is never a failure kind."""

    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    AUTH_FAILED = "auth_failed"
    UNAVAILABLE = "unavailable"
    NOT_CONFIGURED = "not_configured"


RETRYABLE_KINDS = frozenset(
    {FailureKind.TIMEOUT, FailureKind.RATE_LIMITED, FailureKind.UNAVAILABLE}
)


class ResiliencyError(Exception):
    """A typed failure. Auth and configuration variants never retry."""

    def __init__(self, kind: FailureKind, detail: str = "") -> None:
        label = f"{kind.value}" if not detail else f"{kind.value}: {detail}"
        super().__init__(label)
        self.kind = kind
        self.retry_after_s: float | None = None

    def with_retry_after(self, seconds: float) -> ResiliencyError:
        """Attach a first-party Retry-After hint. Capped by policy at sleep time."""
        self.retry_after_s = seconds
        return self


class AuthFailedError(ResiliencyError):
    """Credentials or permission failure. Blocks the leg, never retries."""

    def __init__(self, detail: str = "") -> None:
        super().__init__(FailureKind.AUTH_FAILED, detail)


class NotConfiguredError(ResiliencyError):
    """Missing provider or store wiring. A boot bug, never retried."""

    def __init__(self, detail: str = "") -> None:
        super().__init__(FailureKind.NOT_CONFIGURED, detail)


def retryable(exc: BaseException) -> bool:
    """True only for retryable typed failures and known transient stdlib errors."""
    if isinstance(exc, AuthFailedError | NotConfiguredError):
        return False
    if isinstance(exc, ResiliencyError):
        return exc.kind in RETRYABLE_KINDS
    return isinstance(exc, TimeoutError | ConnectionError)


def retry_after_s(exc: BaseException, cap: float) -> float | None:
    """First-party delay hint capped by policy. None when absent or invalid."""
    raw = getattr(exc, "retry_after_s", None)
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    if raw < 0:
        return None
    return min(float(raw), cap)


def classify(exc: BaseException) -> FailureKind | None:
    """Map known errors to the taxonomy. Unknown errors return None."""
    if isinstance(exc, ResiliencyError):
        return exc.kind
    if isinstance(exc, TimeoutError):
        return FailureKind.TIMEOUT
    if isinstance(exc, PermissionError):
        return FailureKind.AUTH_FAILED
    if isinstance(exc, ConnectionError):
        return FailureKind.UNAVAILABLE
    return None
