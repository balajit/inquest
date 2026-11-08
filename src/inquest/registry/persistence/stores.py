"""Repository registry store over native async sessions. Commits before returning.

Onboarding calls record: a persistence failure is raised to the caller,
because the registry is the onboarding system of record. A missing row means
uncaptured, never silent.
"""

from __future__ import annotations

from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.telemetry import timed, traced
from inquest.registry.model import RepositoryDetails
from inquest.registry.persistence.repositories import RepositoryRegistryRepository

logger = get_logger(__name__)


class DbRepositoryRegistryStore:
    """Registry captures backed by the investigations database."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("registry.store.record")
    @timed("registry.store.record")
    async def record(self, entry: RepositoryDetails) -> RepositoryDetails:
        """Upsert one capture; replay returns recorded. Commits before returning."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await RepositoryRegistryRepository(session).record(entry)
            await session.commit()
            logger.info(
                "repository registry stored tenant_id=%s repo_root=%s digest=%s",
                stored.tenant_id,
                stored.repo_root,
                stored.registry_digest,
            )
            return stored

    @traced("registry.store.get")
    @timed("registry.store.get")
    async def get(self, tenant_id: str, repo_root: str) -> RepositoryDetails | None:
        """Return one recorded capture, or None. Powers idempotent onboarding."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await RepositoryRegistryRepository(session).get(tenant_id, repo_root)

    @traced("registry.store.list")
    @timed("registry.store.list")
    async def list_for_tenant(self, tenant_id: str) -> list[RepositoryDetails]:
        """Captures in repo_root order. Tenant predicate on every row."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await RepositoryRegistryRepository(session).list_for_tenant(tenant_id)

    @traced("registry.store.remove")
    @timed("registry.store.remove")
    async def remove(self, tenant_id: str, repo_root: str) -> bool:
        """Delete one capture by full natural key. False when absent."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            removed = await RepositoryRegistryRepository(session).remove(tenant_id, repo_root)
            await session.commit()
            if removed:
                logger.info(
                    "repository registry removed tenant_id=%s repo_root=%s",
                    tenant_id,
                    repo_root,
                )
            return removed


__all__ = ["DbRepositoryRegistryStore"]
