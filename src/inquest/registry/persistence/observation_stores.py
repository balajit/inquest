"""Transient observation store over native async sessions. Commits before returning.

Same digest replays recorded observations: the discovery loop skips
re-derivation when rows already exist for the corpus. A missing row set means
undiscovered, never silent.
"""

from __future__ import annotations

from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.telemetry import timed, traced
from inquest.registry.model import TransientTypeObservation
from inquest.registry.persistence.observation_repositories import (
    TransientTypeObservationRepository,
)

logger = get_logger(__name__)


class DbTransientObservationStore:
    """Discovery observations backed by the investigations database."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("registry.store.observation.record")
    @timed("registry.store.observation.record")
    async def record(self, entry: TransientTypeObservation) -> TransientTypeObservation:
        """Insert one observation; replay returns recorded. Commits before returning."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await TransientTypeObservationRepository(session).record(entry)
            await session.commit()
            logger.info(
                "transient observation stored tenant_id=%s repo_root=%s type=%s pass=%d",
                stored.tenant_id,
                stored.repo_root,
                stored.type_name,
                stored.discovered_pass,
            )
            return stored

    @traced("registry.store.observation.list")
    @timed("registry.store.observation.list")
    async def list_for_corpus(
        self, tenant_id: str, repo_root: str, corpus_digest: str
    ) -> list[TransientTypeObservation]:
        """Recorded observations for one corpus digest, in type-name order."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await TransientTypeObservationRepository(session).list_for_corpus(
                tenant_id, repo_root, corpus_digest
            )


__all__ = ["DbTransientObservationStore"]
