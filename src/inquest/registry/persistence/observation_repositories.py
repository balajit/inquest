"""Transient observation repository. Session in, domain values out; never engines."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from inquest.foundation.logging import get_logger
from inquest.registry.model import TransientTypeObservation
from inquest.registry.persistence.observation_models import TransientTypeObservationRow

logger = get_logger(__name__)


def _row_to_domain(row: TransientTypeObservationRow) -> TransientTypeObservation:
    """Rebuild the recorded observation. Rows were validated at write time."""
    return TransientTypeObservation(
        tenant_id=row.tenant_id,
        repo_root=row.repo_root,
        corpus_digest=row.corpus_digest,
        type_name=row.type_name,
        kind=row.kind,  # type: ignore[arg-type]
        delegate_target=row.delegate_target,
        evidence=dict(row.evidence),
        discovered_pass=row.discovered_pass,
    )


class TransientTypeObservationRepository:
    """Observation rows keyed by tenant, repo, corpus digest, and type."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, entry: TransientTypeObservation) -> TransientTypeObservation:
        """Insert one observation. Same digest replays recorded, never re-discovers."""
        row = await self._row(
            entry.tenant_id, entry.repo_root, entry.corpus_digest, entry.type_name
        )
        if row is not None:
            logger.debug(
                "transient observation replayed tenant_id=%s repo_root=%s type=%s",
                entry.tenant_id,
                entry.repo_root,
                entry.type_name,
            )
            return _row_to_domain(row)
        self._session.add(
            TransientTypeObservationRow(
                tenant_id=entry.tenant_id,
                repo_root=entry.repo_root,
                corpus_digest=entry.corpus_digest,
                type_name=entry.type_name,
                kind=entry.kind,
                delegate_target=entry.delegate_target,
                evidence=dict(entry.evidence),
                discovered_pass=entry.discovered_pass,
            )
        )
        await self._session.flush()
        logger.debug(
            "transient observation recorded tenant_id=%s repo_root=%s type=%s pass=%d",
            entry.tenant_id,
            entry.repo_root,
            entry.type_name,
            entry.discovered_pass,
        )
        return entry

    async def list_for_corpus(
        self, tenant_id: str, repo_root: str, corpus_digest: str
    ) -> list[TransientTypeObservation]:
        """Observations for one corpus digest, in type-name order."""
        result = await self._session.execute(
            select(TransientTypeObservationRow)
            .where(
                TransientTypeObservationRow.tenant_id == tenant_id,
                TransientTypeObservationRow.repo_root == repo_root,
                TransientTypeObservationRow.corpus_digest == corpus_digest,
            )
            .order_by(TransientTypeObservationRow.type_name)
        )
        return [_row_to_domain(row) for row in result.scalars().all()]

    async def _row(
        self, tenant_id: str, repo_root: str, corpus_digest: str, type_name: str
    ) -> TransientTypeObservationRow | None:
        """One row by full natural key. None when this corpus never observed it."""
        result = await self._session.execute(
            select(TransientTypeObservationRow).where(
                TransientTypeObservationRow.tenant_id == tenant_id,
                TransientTypeObservationRow.repo_root == repo_root,
                TransientTypeObservationRow.corpus_digest == corpus_digest,
                TransientTypeObservationRow.type_name == type_name,
            )
        )
        return result.scalars().first()


__all__ = ["TransientTypeObservationRepository"]
