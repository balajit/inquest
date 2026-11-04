"""Contextvars propagation. Asyncio-safe; threads use copy_context at the edge."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from inquest.foundation.context.core.carriers import ContextCarriers

_tenant: ContextVar[str | None] = ContextVar("inquest_tenant", default=None)
_investigation: ContextVar[str | None] = ContextVar("inquest_investigation", default=None)
_correlation: ContextVar[str | None] = ContextVar("inquest_correlation", default=None)


def tenant_id() -> str | None:
    """Return the current tenant without mutating state."""
    return _tenant.get()


def investigation_id() -> str | None:
    """Return the current investigation without mutating state."""
    return _investigation.get()


def correlation_id() -> str | None:
    """Return the current correlation id without mutating state."""
    return _correlation.get()


def get_carriers() -> ContextCarriers:
    """Snapshot all three carriers into one immutable value."""
    return ContextCarriers(
        tenant_id=_tenant.get(),
        investigation_id=_investigation.get(),
        correlation_id=_correlation.get(),
    )


def clear_all() -> None:
    """Reset all carriers. Used by tests and request teardown."""
    _tenant.set(None)
    _investigation.set(None)
    _correlation.set(None)


@contextmanager
def scoped(
    tenant: str | None = None,
    investigation: str | None = None,
    correlation: str | None = None,
) -> Iterator[None]:
    """Set carriers for a scope, restoring prior values on exit.

    Only non-None arguments overwrite, so nested scopes compose.
    """
    prev = get_carriers()
    if tenant is not None:
        _tenant.set(tenant)
    if investigation is not None:
        _investigation.set(investigation)
    if correlation is not None:
        _correlation.set(correlation)
    try:
        yield
    finally:
        _tenant.set(prev.tenant_id)
        _investigation.set(prev.investigation_id)
        _correlation.set(prev.correlation_id)
