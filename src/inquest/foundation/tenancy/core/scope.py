"""Tenant resolution from the call or the carriers. Pure, no I/O."""

from __future__ import annotations

from inquest.foundation.context import tenant_id as carrier_tenant
from inquest.foundation.tenancy.core.errors import TenantMismatch, TenantMissing


def require_tenant(explicit: str | None = None) -> str:
    """Resolve the tenant: explicit wins, carriers back up, absence raises.

    Both set and disagreeing means mismatch. Neither set means missing.
    """
    scoped = carrier_tenant()
    if explicit is not None and scoped is not None and explicit != scoped:
        raise TenantMismatch
    resolved = explicit if explicit is not None else scoped
    if resolved is None:
        raise TenantMissing
    return resolved


def ensure_tenant(actual: str | None, expected: str) -> str:
    """Assert a row or claim tenant matches the expected scope."""
    if actual != expected:
        raise TenantMismatch
    return actual
