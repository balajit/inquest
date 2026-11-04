"""In-memory quota enforcer. Single process; Postgres variant arrives later."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class QuotaDecision:
    """One consumption verdict."""

    allowed: bool
    remaining: int
    limit: int


class InMemoryQuotaEnforcer:
    """Sliding-window consumption per tenant and scope. Testable without I/O."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = {}
        self._lock = asyncio.Lock()

    async def check_and_consume(
        self, tenant_id: str, scope: str, limit: int, window_s: float
    ) -> QuotaDecision:
        """Consume one unit when under the limit. Never raises on exhaustion."""
        now = time.monotonic()
        async with self._lock:
            hits = self._hits.setdefault((tenant_id, scope), deque())
            while hits and hits[0] <= now - window_s:
                hits.popleft()
            if len(hits) >= limit:
                return QuotaDecision(allowed=False, remaining=0, limit=limit)
            hits.append(now)
            return QuotaDecision(allowed=True, remaining=limit - len(hits), limit=limit)
