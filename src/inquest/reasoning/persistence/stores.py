"""Reasoning stores over native async sessions. No bridge loop indirection.

Unlike the C06/C11 sync stores, every caller here is async (the turn loop),
so these stores open pool sessions directly instead of hopping through the
shared blocking bridge. Repositories still take sessions, never engines.
"""

from __future__ import annotations

from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.telemetry import timed, traced
from inquest.reasoning.model import ClaimDraft, MemoryEntry, TurnRecord
from inquest.reasoning.persistence.repositories import (
    ClaimRepository,
    MemoryRepository,
    TurnRepository,
)

logger = get_logger(__name__)


class DbTurnStore:
    """Turn records backed by the investigations database."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("reasoning.store.turn.record")
    @timed("reasoning.store.turn.record")
    async def record(self, entry: TurnRecord) -> TurnRecord:
        """Insert one turn; replay returns recorded. Commits before returning."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await TurnRepository(session).record(entry)
            await session.commit()
            return stored

    @traced("reasoning.store.turn.get")
    @timed("reasoning.store.turn.get")
    async def get(
        self, tenant_id: str, investigation_id: str, turn_index: int
    ) -> TurnRecord | None:
        """Return one recorded turn, or None. Powers idempotent replay."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await TurnRepository(session).get(tenant_id, investigation_id, turn_index)

    @traced("reasoning.store.turn.list")
    @timed("reasoning.store.turn.list")
    async def list_for_investigation(
        self, tenant_id: str, investigation_id: str
    ) -> list[TurnRecord]:
        """Turns in index order."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await TurnRepository(session).list_for_investigation(tenant_id, investigation_id)

    @traced("reasoning.store.turn.tokens")
    @timed("reasoning.store.turn.tokens")
    async def tokens_for_investigation(self, tenant_id: str, investigation_id: str) -> int:
        """Total billed tokens. Drives the token ceiling."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await TurnRepository(session).tokens_for_investigation(
                tenant_id, investigation_id
            )


class DbMemoryStore:
    """Memory entries backed by the investigations database. Implements the port."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("reasoning.store.memory.read")
    @timed("reasoning.store.memory.read")
    async def read(self, tenant_id: str, investigation_id: str) -> tuple[MemoryEntry, ...]:
        """Stored entries for one investigation, key order."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await MemoryRepository(session).read(tenant_id, investigation_id)

    @traced("reasoning.store.memory.write")
    @timed("reasoning.store.memory.write")
    async def write(self, entry: MemoryEntry) -> MemoryEntry:
        """Upsert one entry. Commits before returning."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await MemoryRepository(session).write(entry)
            await session.commit()
            logger.info(
                "reasoning memory stored tenant_id=%s key=%s chars=%d",
                stored.tenant_id,
                entry.key,
                len(entry.payload),
            )
            return stored


class DbClaimStore:
    """Claim drafts backed by the investigations database."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("reasoning.store.claim.save")
    @timed("reasoning.store.claim.save")
    async def save(self, draft: ClaimDraft, turn_index: int) -> ClaimDraft:
        """Upsert one claim for its turn. Commits before returning."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await ClaimRepository(session).save(draft, turn_index)
            await session.commit()
            logger.info(
                "reasoning claim stored tenant_id=%s turn_index=%d provability=%s",
                stored.tenant_id,
                turn_index,
                stored.provability.value,
            )
            return stored

    @traced("reasoning.store.claim.get")
    @timed("reasoning.store.claim.get")
    async def get(
        self, tenant_id: str, investigation_id: str, turn_index: int
    ) -> ClaimDraft | None:
        """Return the claim drafted on one turn, or None."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await ClaimRepository(session).get(tenant_id, investigation_id, turn_index)

    @traced("reasoning.store.claim.list")
    @timed("reasoning.store.claim.list")
    async def list_for_investigation(
        self, tenant_id: str, investigation_id: str
    ) -> list[ClaimDraft]:
        """Claims in turn order."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await ClaimRepository(session).list_for_investigation(
                tenant_id, investigation_id
            )


__all__ = ["DbClaimStore", "DbMemoryStore", "DbTurnStore"]
