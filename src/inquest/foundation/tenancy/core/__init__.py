"""Scope helpers, guards, quota, and policy. Enforcement before any I/O."""

from inquest.foundation.tenancy.core.errors import (
    PolicyDenied,
    QuotaExhausted,
    TenantMismatch,
    TenantMissing,
)
from inquest.foundation.tenancy.core.guards import quota_guarded, tenant_scoped
from inquest.foundation.tenancy.core.policy import check_attributes, has_role, require_roles
from inquest.foundation.tenancy.core.quota import InMemoryQuotaEnforcer, QuotaDecision
from inquest.foundation.tenancy.core.scope import ensure_tenant, require_tenant

__all__ = [
    "InMemoryQuotaEnforcer",
    "PolicyDenied",
    "QuotaDecision",
    "QuotaExhausted",
    "TenantMismatch",
    "TenantMissing",
    "check_attributes",
    "ensure_tenant",
    "has_role",
    "quota_guarded",
    "require_roles",
    "require_tenant",
    "tenant_scoped",
]
