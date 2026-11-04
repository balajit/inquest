"""Typed tenancy failures. Names and scopes only, never values."""

from __future__ import annotations


class TenantMissing(RuntimeError):
    """No tenant in the call or the carriers. Fails before any I/O."""

    def __init__(self) -> None:
        super().__init__("tenant missing: pass tenant_id or set scope")


class TenantMismatch(RuntimeError):
    """Explicit tenant disagrees with the scoped carrier."""

    def __init__(self) -> None:
        super().__init__("tenant mismatch: explicit tenant_id differs from scope")


class QuotaExhausted(RuntimeError):
    """Quota consumed for the scope. Fail-closed with scope and limit only."""

    def __init__(self, tenant_id: str, scope: str, limit: int) -> None:
        super().__init__(f"quota exhausted: scope={scope} limit={limit}")
        self.tenant_id = tenant_id
        self.scope = scope
        self.limit = limit


class PolicyDenied(RuntimeError):
    """Role or attribute check failed. Names the missing requirement only."""

    def __init__(self, requirement: str) -> None:
        super().__init__(f"policy denied: missing {requirement}")
        self.requirement = requirement
