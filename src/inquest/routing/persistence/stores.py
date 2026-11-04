"""Routing decision store over native async sessions. Commits before returning.

The turn loop calls record best-effort: a persistence failure is logged and
the turn continues blind, because routing history is observability, not the
investigation's critical path. A missing row means unwritten, never silent.
"""

from __future__ import annotations

from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.telemetry import timed, traced
from inquest.routing.model import RoutingDecision
from inquest.routing.persistence.repositories import RoutingDecisionRepository

logger = get_logger(__name__)


class DbRoutingDecisionStore:
    """Decision records backed by the investigations database."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("routing.store.decision.record")
    @timed("routing.store.decision.record")
    async def record(self, entry: RoutingDecision) -> RoutingDecision:
        """Insert one decision; replay returns recorded. Commits before returning."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await RoutingDecisionRepository(session).record(entry)
            await session.commit()
            return stored

    @traced("routing.store.decision.get")
    @timed("routing.store.decision.get")
    async def get(
        self, tenant_id: str, investigation_id: str, turn_index: int, strategy: str
    ) -> RoutingDecision | None:
        """Return one recorded decision, or None. Powers idempotent replay."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await RoutingDecisionRepository(session).get(
                tenant_id, investigation_id, turn_index, strategy
            )

    @traced("routing.store.decision.list")
    @timed("routing.store.decision.list")
    async def list_for_investigation(
        self, tenant_id: str, investigation_id: str
    ) -> list[RoutingDecision]:
        """Both engines' decisions in turn order. Tenant predicate on every row."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await RoutingDecisionRepository(session).list_for_investigation(
                tenant_id, investigation_id
            )


__all__ = ["DbRoutingDecisionStore"]
