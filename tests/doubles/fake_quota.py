"""Scripted quota fake for guard contract tests. Test-only."""

from __future__ import annotations

from inquest.foundation.tenancy import QuotaDecision


class FakeQuotaEnforcer:
    """Answer from a script. Empty script means allowed with full remaining."""

    def __init__(self, script: list[bool] | None = None, limit: int = 10) -> None:
        self._script = list(script or [])
        self._limit = limit
        self.calls: list[tuple[str, str]] = []

    async def check_and_consume(
        self, tenant_id: str, scope: str, limit: int, window_s: float
    ) -> QuotaDecision:
        """Pop the next verdict; default allows."""
        self.calls.append((tenant_id, scope))
        allowed = self._script.pop(0) if self._script else True
        return QuotaDecision(allowed=allowed, remaining=self._limit if allowed else 0, limit=limit)
