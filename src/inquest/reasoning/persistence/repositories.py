"""Reasoning repositories. Row mappers over checked-out sessions, tenant asserted."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from inquest.foundation.logging import get_logger
from inquest.reasoning.model import (
    AgentAction,
    ClaimDraft,
    ClassificationResult,
    MemoryEntry,
    ProvabilityStatus,
    TurnRecord,
)
from inquest.reasoning.persistence.models import (
    ReasoningClaimRow,
    ReasoningMemoryRow,
    ReasoningTurnRow,
)

logger = get_logger(__name__)


def _turn_to_domain(row: ReasoningTurnRow) -> TurnRecord:
    """Map one turn row. Tenant attribution happens at the evidence edge."""
    return TurnRecord(
        tenant_id=row.tenant_id,
        investigation_id=row.investigation_id,
        turn_index=int(row.turn_index),
        frame_id=row.frame_id,
        frame_version=row.frame_version,
        action=AgentAction(row.action),
        done=row.done,
        note=row.note,
        error_kind=row.error_kind or "",
        tokens_used=int(row.tokens_used),
        turn_key=row.turn_key,
        classification=ClassificationResult.model_validate(row.classification)
        if row.classification is not None
        else None,
    )


def _claim_to_domain(row: ReasoningClaimRow) -> ClaimDraft:
    """Map one claim row. Citations stored as plain JSON dicts."""
    from inquest.evidence.model import EvidenceSource
    from inquest.reasoning.model import ClaimCitation

    return ClaimDraft(
        tenant_id=row.tenant_id,
        investigation_id=row.investigation_id,
        statement=row.statement,
        citations=tuple(
            ClaimCitation(
                source=EvidenceSource(str(entry["source"])),
                datasource_id=str(entry["datasource_id"]),
                ref=str(entry["ref"]),
            )
            for entry in row.citations
        ),
        orientation_only=row.orientation_only,
        provability=ProvabilityStatus(row.provability),
    )


class TurnRepository:
    """Turn rows keyed by natural key and by turn key."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, entry: TurnRecord) -> TurnRecord:
        """Insert one turn. Existing natural key returns recorded (replay)."""
        row = await self._row(entry.tenant_id, entry.investigation_id, entry.turn_index)
        if row is not None:
            logger.debug(
                "reasoning turn replayed tenant_id=%s turn_index=%d",
                entry.tenant_id,
                entry.turn_index,
            )
            return _turn_to_domain(row)
        self._session.add(
            ReasoningTurnRow(
                tenant_id=entry.tenant_id,
                investigation_id=entry.investigation_id,
                turn_index=entry.turn_index,
                frame_id=entry.frame_id,
                frame_version=entry.frame_version,
                action=entry.action.value,
                done=entry.done,
                note=entry.note,
                error_kind=entry.error_kind or None,
                tokens_used=entry.tokens_used,
                turn_key=entry.turn_key,
                classification=entry.classification.model_dump(mode="json")
                if entry.classification is not None
                else None,
            )
        )
        await self._session.flush()
        logger.debug(
            "reasoning turn recorded tenant_id=%s turn_index=%d action=%s",
            entry.tenant_id,
            entry.turn_index,
            entry.action.value,
        )
        return entry

    async def get(
        self, tenant_id: str, investigation_id: str, turn_index: int
    ) -> TurnRecord | None:
        """Return one recorded turn, or None when absent."""
        row = await self._row(tenant_id, investigation_id, turn_index)
        return _turn_to_domain(row) if row is not None else None

    async def list_for_investigation(
        self, tenant_id: str, investigation_id: str
    ) -> list[TurnRecord]:
        """Turns in index order. Tenant predicate on every row."""
        result = await self._session.execute(
            select(ReasoningTurnRow)
            .where(
                ReasoningTurnRow.tenant_id == tenant_id,
                ReasoningTurnRow.investigation_id == investigation_id,
            )
            .order_by(ReasoningTurnRow.turn_index)
        )
        return [_turn_to_domain(row) for row in result.scalars().all()]

    async def tokens_for_investigation(self, tenant_id: str, investigation_id: str) -> int:
        """Total billed tokens for one investigation. Drives the token ceiling."""
        result = await self._session.execute(
            select(func.coalesce(func.sum(ReasoningTurnRow.tokens_used), 0)).where(
                ReasoningTurnRow.tenant_id == tenant_id,
                ReasoningTurnRow.investigation_id == investigation_id,
            )
        )
        return int(result.scalar_one())

    async def _row(
        self, tenant_id: str, investigation_id: str, turn_index: int
    ) -> ReasoningTurnRow | None:
        result = await self._session.execute(
            select(ReasoningTurnRow).where(
                ReasoningTurnRow.tenant_id == tenant_id,
                ReasoningTurnRow.investigation_id == investigation_id,
                ReasoningTurnRow.turn_index == turn_index,
            )
        )
        return result.scalars().first()


class MemoryRepository:
    """Memory entries keyed by (tenant, investigation, key). Upsert writes."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def write(self, entry: MemoryEntry) -> MemoryEntry:
        """Upsert one entry. Returns it as stored."""
        row = await self._row(entry.tenant_id, entry.investigation_id, entry.key)
        if row is None:
            self._session.add(
                ReasoningMemoryRow(
                    tenant_id=entry.tenant_id,
                    investigation_id=entry.investigation_id,
                    key=entry.key,
                    payload=entry.payload,
                )
            )
        else:
            row.payload = entry.payload
        await self._session.flush()
        logger.debug(
            "reasoning memory written tenant_id=%s key=%s chars=%d",
            entry.tenant_id,
            entry.key,
            len(entry.payload),
        )
        return entry

    async def read(self, tenant_id: str, investigation_id: str) -> tuple[MemoryEntry, ...]:
        """Stored entries for one investigation, key order."""
        result = await self._session.execute(
            select(ReasoningMemoryRow)
            .where(
                ReasoningMemoryRow.tenant_id == tenant_id,
                ReasoningMemoryRow.investigation_id == investigation_id,
            )
            .order_by(ReasoningMemoryRow.key)
        )
        return tuple(
            MemoryEntry(
                tenant_id=row.tenant_id,
                investigation_id=row.investigation_id,
                key=row.key,
                payload=row.payload,
            )
            for row in result.scalars().all()
        )

    async def _row(
        self, tenant_id: str, investigation_id: str, key: str
    ) -> ReasoningMemoryRow | None:
        result = await self._session.execute(
            select(ReasoningMemoryRow).where(
                ReasoningMemoryRow.tenant_id == tenant_id,
                ReasoningMemoryRow.investigation_id == investigation_id,
                ReasoningMemoryRow.key == key,
            )
        )
        return result.scalars().first()


class ClaimRepository:
    """Claim drafts, at most one per turn. C03 will ascertain by row id."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save(self, draft: ClaimDraft, turn_index: int) -> ClaimDraft:
        """Upsert one claim for its turn. Returns it as stored."""
        row = await self._row(draft.tenant_id, draft.investigation_id, turn_index)
        payload = [citation.model_dump(mode="json") for citation in draft.citations]
        if row is None:
            self._session.add(
                ReasoningClaimRow(
                    tenant_id=draft.tenant_id,
                    investigation_id=draft.investigation_id,
                    turn_index=turn_index,
                    statement=draft.statement,
                    citations=payload,
                    orientation_only=draft.orientation_only,
                    provability=draft.provability.value,
                )
            )
        else:
            row.statement = draft.statement
            row.citations = payload
            row.orientation_only = draft.orientation_only
            row.provability = draft.provability.value
        await self._session.flush()
        logger.debug(
            "reasoning claim saved tenant_id=%s turn_index=%d provability=%s",
            draft.tenant_id,
            turn_index,
            draft.provability.value,
        )
        return draft

    async def get(
        self, tenant_id: str, investigation_id: str, turn_index: int
    ) -> ClaimDraft | None:
        """Return the claim drafted on one turn, or None."""
        row = await self._row(tenant_id, investigation_id, turn_index)
        return _claim_to_domain(row) if row is not None else None

    async def list_for_investigation(
        self, tenant_id: str, investigation_id: str
    ) -> list[ClaimDraft]:
        """Claims in turn order. Tenant predicate on every row."""
        result = await self._session.execute(
            select(ReasoningClaimRow)
            .where(
                ReasoningClaimRow.tenant_id == tenant_id,
                ReasoningClaimRow.investigation_id == investigation_id,
            )
            .order_by(ReasoningClaimRow.turn_index)
        )
        return [_claim_to_domain(row) for row in result.scalars().all()]

    async def _row(
        self, tenant_id: str, investigation_id: str, turn_index: int
    ) -> ReasoningClaimRow | None:
        result = await self._session.execute(
            select(ReasoningClaimRow).where(
                ReasoningClaimRow.tenant_id == tenant_id,
                ReasoningClaimRow.investigation_id == investigation_id,
                ReasoningClaimRow.turn_index == turn_index,
            )
        )
        return result.scalars().first()


__all__ = ["ClaimRepository", "MemoryRepository", "TurnRepository"]
