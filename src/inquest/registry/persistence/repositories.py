"""Repository registry repository. Session in, domain values out; never engines."""

from __future__ import annotations

from typing import Literal

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from inquest.foundation.logging import get_logger
from inquest.registry.model import RepositoryDetails, ServiceConnection
from inquest.registry.persistence.models import RepositoryRegistryRow

logger = get_logger(__name__)


class RegistryRowError(ValueError):
    """One stored row violates the capture contract. Names the row, never the payload."""


def _row_to_domain(row: RepositoryRegistryRow) -> RepositoryDetails:
    """Rebuild the recorded capture. Legacy rows predate the contract, so a
    violation fails closed naming tenant and repo instead of a bare 500."""
    try:
        # Null kind marks pre-kind rows: service iff services were recorded.
        stored_kind = getattr(row, "kind", None) or ""
        kind: Literal["service", "library"] = "service" if row.services else "library"
        if stored_kind in ("service", "library"):
            kind = stored_kind  # type: ignore[assignment]
        return RepositoryDetails(
            tenant_id=row.tenant_id,
            repo_root=row.repo_root,
            name=row.name,
            kind=kind,
            services=tuple(row.services),
            provides=tuple(getattr(row, "provides", None) or []),
            external_services=tuple(
                ServiceConnection.model_validate(item) for item in row.external_services
            ),
            datasources=tuple(row.datasources),
            datasource_schemas={
                str(key): [str(item) for item in value]
                for key, value in dict(getattr(row, "datasource_schemas", None) or {}).items()
            },
            ignored_findings=tuple(getattr(row, "ignored_findings", None) or []),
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
    except ValidationError as exc:
        logger.warning(
            "registry row violates the capture contract tenant_id=%s repo_root=%s",
            row.tenant_id,
            row.repo_root,
            exc_info=True,
        )
        detail = str(exc.errors()[0].get("msg", "invalid")) if exc.errors() else "invalid"
        raise RegistryRowError(
            f"registry row violates the capture contract: "
            f"tenant_id={row.tenant_id} repo_root={row.repo_root} ({detail}); "
            f"repair with a direct UPDATE or re-capture"
        ) from exc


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
                    kind=entry.kind,
                    services=list(entry.services),
                    provides=list(entry.provides),
                    external_services=[
                        item.model_dump(mode="json") for item in entry.external_services
                    ],
                    datasources=list(entry.datasources),
                    datasource_schemas={
                        key: list(value) for key, value in dict(entry.datasource_schemas).items()
                    },
                    ignored_findings=list(entry.ignored_findings),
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
        row.kind = entry.kind
        row.services = list(entry.services)
        row.provides = list(entry.provides)
        row.external_services = [item.model_dump(mode="json") for item in entry.external_services]
        row.datasources = list(entry.datasources)
        row.datasource_schemas = {
            key: list(value) for key, value in dict(entry.datasource_schemas).items()
        }
        row.ignored_findings = list(entry.ignored_findings)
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
        """Captures in repo_root order, skipping rows that violate the contract.

        One legacy row must not sink the whole list; each skip is already
        warning-logged with tenant and repo by _row_to_domain. Use get()
        for the strict single-row read that names the violation.
        """
        rows: list[RepositoryDetails] = []
        result = await self._session.execute(
            select(RepositoryRegistryRow)
            .where(RepositoryRegistryRow.tenant_id == tenant_id)
            .order_by(RepositoryRegistryRow.repo_root)
        )
        for row in result.scalars().all():
            try:
                rows.append(_row_to_domain(row))
            except RegistryRowError:
                continue
        return rows

    async def _row(self, tenant_id: str, repo_root: str) -> RepositoryRegistryRow | None:
        """One row by full natural key. None when this repo was never captured."""
        result = await self._session.execute(
            select(RepositoryRegistryRow).where(
                RepositoryRegistryRow.tenant_id == tenant_id,
                RepositoryRegistryRow.repo_root == repo_root,
            )
        )
        return result.scalars().first()

    async def remove(self, tenant_id: str, repo_root: str) -> bool:
        """Delete one capture by full natural key. False when absent."""
        row = await self._row(tenant_id, repo_root)
        if row is None:
            return False
        await self._session.delete(row)
        return True


__all__ = ["RegistryRowError", "RepositoryRegistryRepository"]
