"""Repository registry repository. Session in, domain values out; never engines."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from inquest.foundation.logging import get_logger
from inquest.registry.model import RepositoryDetails, ServiceConnection
from inquest.registry.persistence.models import RepositoryRegistryRow

logger = get_logger(__name__)


def _row_to_domain(row: RepositoryRegistryRow) -> RepositoryDetails:
    """Rebuild the recorded capture. Stored rows were validated at write time."""
    return RepositoryDetails(
        tenant_id=row.tenant_id,
        repo_root=row.repo_root,
        name=row.name,
        services=tuple(row.services),
        external_services=tuple(
            ServiceConnection.model_validate(item) for item in row.external_services
        ),
        datasources=tuple(row.datasources),
        owns=tuple(row.owns),
        aliases=tuple(row.aliases),
        exposed_paths=tuple(row.exposed_paths),
        summary=row.summary,
        responsibilities=row.responsibilities,
        workflows=row.workflows,
        inventory_digest=row.inventory_digest,
        registry_digest=row.registry_digest,
        source_revision=row.source_revision,
        evidence=dict(row.evidence),
    )


class RepositoryRegistryRepository:
    """Registry rows keyed by tenant plus repo root."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, entry: RepositoryDetails) -> RepositoryDetails:
        """Upsert one capture by natural key. Same content replays recorded."""
        row = await self._row(entry.tenant_id, entry.repo_root)
        if row is None:
            self._session.add(
                RepositoryRegistryRow(
                    tenant_id=entry.tenant_id,
                    repo_root=entry.repo_root,
                    name=entry.name,
                    services=list(entry.services),
                    external_services=[
                        item.model_dump(mode="json") for item in entry.external_services
                    ],
                    datasources=list(entry.datasources),
                    owns=list(entry.owns),
                    aliases=list(entry.aliases),
                    exposed_paths=list(entry.exposed_paths),
                    summary=entry.summary,
                    responsibilities=entry.responsibilities,
                    workflows=entry.workflows,
                    inventory_digest=entry.inventory_digest,
                    registry_digest=entry.registry_digest,
                    source_revision=entry.source_revision,
                    evidence=dict(entry.evidence),
                )
            )
            await self._session.flush()
            logger.debug(
                "repository registry recorded tenant_id=%s repo_root=%s",
                entry.tenant_id,
                entry.repo_root,
            )
            return entry
        row.name = entry.name
        row.services = list(entry.services)
        row.external_services = [item.model_dump(mode="json") for item in entry.external_services]
        row.datasources = list(entry.datasources)
        row.owns = list(entry.owns)
        row.aliases = list(entry.aliases)
        row.exposed_paths = list(entry.exposed_paths)
        row.summary = entry.summary
        row.responsibilities = entry.responsibilities
        row.workflows = entry.workflows
        row.inventory_digest = entry.inventory_digest
        row.registry_digest = entry.registry_digest
        row.source_revision = entry.source_revision
        row.evidence = dict(entry.evidence)
        await self._session.flush()
        logger.debug(
            "repository registry updated tenant_id=%s repo_root=%s",
            entry.tenant_id,
            entry.repo_root,
        )
        return entry

    async def get(self, tenant_id: str, repo_root: str) -> RepositoryDetails | None:
        """Return one recorded capture, or None when absent."""
        row = await self._row(tenant_id, repo_root)
        return _row_to_domain(row) if row is not None else None

    async def list_for_tenant(self, tenant_id: str) -> list[RepositoryDetails]:
        """Captures in repo_root order. Tenant predicate on every row."""
        result = await self._session.execute(
            select(RepositoryRegistryRow)
            .where(RepositoryRegistryRow.tenant_id == tenant_id)
            .order_by(RepositoryRegistryRow.repo_root)
        )
        return [_row_to_domain(row) for row in result.scalars().all()]

    async def _row(self, tenant_id: str, repo_root: str) -> RepositoryRegistryRow | None:
        """One row by full natural key. None when this repo was never captured."""
        result = await self._session.execute(
            select(RepositoryRegistryRow).where(
                RepositoryRegistryRow.tenant_id == tenant_id,
                RepositoryRegistryRow.repo_root == repo_root,
            )
        )
        return result.scalars().first()


__all__ = ["RepositoryRegistryRepository"]
