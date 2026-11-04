"""Seam. Enforcers implement this; quota_guarded consumes it."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from inquest.foundation.tenancy.core.quota import QuotaDecision


@runtime_checkable
class QuotaEnforcerPort(Protocol):
    """Check and consume quota. Single-process or Postgres-backed behind this port."""

    async def check_and_consume(
        self, tenant_id: str, scope: str, limit: int, window_s: float
    ) -> QuotaDecision:
        """Consume one unit. False means exhausted; never raises on exhaustion."""
        ...
