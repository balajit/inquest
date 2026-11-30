"""Routing decision repository. Session in, domain values out; never engines."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from inquest.foundation.logging import get_logger
from inquest.routing.model import RepoHint, RoutingDecision
from inquest.routing.persistence.models import RoutingDecisionRow

logger = get_logger(__name__)


def _decision_to_domain(row: RoutingDecisionRow) -> RoutingDecision:
    """Rebuild the recorded answer. Stored values were validated at write time."""
    return RoutingDecision(
        tenant_id=row.tenant_id,
        investigation_id=row.investigation_id,
        turn_index=row.turn_index,
        frame_id=row.frame_id,
        strategy=row.strategy,  # type: ignore[arg-type]
        outcome=row.outcome,  # type: ignore[arg-type]
        model=row.model,
        inventory_digest=row.inventory_digest,
        hints=tuple(RepoHint.model_validate(hint) for hint in row.hints),
    )


class RoutingDecisionRepository:
    """Decision rows keyed by tenant, investigation, turn, and engine."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, entry: RoutingDecision) -> RoutingDecision:
        """Insert one decision. Existing natural key returns recorded (replay)."""
        row = await self._row(
            entry.tenant_id, entry.investigation_id, entry.turn_index, entry.strategy
        )
        if row is not None:
            logger.debug(
                "routing decision replayed tenant_id=%s turn_index=%d strategy=%s",
                entry.tenant_id,
                entry.turn_index,
                entry.strategy,
            )
            return _decision_to_domain(row)
        self._session.add(
            RoutingDecisionRow(
                tenant_id=entry.tenant_id,
                investigation_id=entry.investigation_id,
                turn_index=entry.turn_index,
                frame_id=entry.frame_id,
                strategy=entry.strategy,
                outcome=entry.outcome,
                model=entry.model,
                inventory_digest=entry.inventory_digest,
                hints=[hint.model_dump(mode="json") for hint in entry.hints],
            )
        )
        await self._session.flush()
        logger.debug(
            "routing decision recorded tenant_id=%s turn_index=%d strategy=%s hints=%d",
            entry.tenant_id,
            entry.turn_index,
            entry.strategy,
            len(entry.hints),
        )
        return entry

    async def get(
        self, tenant_id: str, investigation_id: str, turn_index: int, strategy: str
    ) -> RoutingDecision | None:
        """Return one recorded decision, or None when absent."""
        row = await self._row(tenant_id, investigation_id, turn_index, strategy)
        return _decision_to_domain(row) if row is not None else None

    async def list_for_investigation(
        self, tenant_id: str, investigation_id: str
    ) -> list[RoutingDecision]:
        """Decisions in turn order, engine second. Tenant predicate on every row."""
        result = await self._session.execute(
            select(RoutingDecisionRow)
            .where(
                RoutingDecisionRow.tenant_id == tenant_id,
                RoutingDecisionRow.investigation_id == investigation_id,
            )
            .order_by(RoutingDecisionRow.turn_index, RoutingDecisionRow.strategy)
        )
        return [_decision_to_domain(row) for row in result.scalars().all()]

    async def _row(
        self, tenant_id: str, investigation_id: str, turn_index: int, strategy: str
    ) -> RoutingDecisionRow | None:
        """One row by full natural key. None when this engine never recorded."""
        result = await self._session.execute(
            select(RoutingDecisionRow).where(
                RoutingDecisionRow.tenant_id == tenant_id,
                RoutingDecisionRow.investigation_id == investigation_id,
                RoutingDecisionRow.turn_index == turn_index,
                RoutingDecisionRow.strategy == strategy,
            )
        )
        return result.scalars().first()


__all__ = ["RoutingDecisionRepository"]
