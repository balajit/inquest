"""Database-backed repo inventory. The live port; files are bootstrap only.

Reads and writes go to the repository_registry table through the registry
store. Inventory writes merge curated fields onto the stored capture and
preserve mined state (connections, source revision, evidence) — a write
through this port can never clobber an extraction.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from inquest.evidence.inventory import StaticRepoInventory
from inquest.foundation.http.core.blocking import run_blocking
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.registry.persistence.stores import DbRepositoryRegistryStore
from inquest.routing.model import RepoEntry, RepoInventoryError

logger = get_logger(__name__)


def _display_name(repo_root: str) -> str:
    """Fallback display name for captures born from inventory rows."""
    name = repo_root.rstrip("/").rsplit("/", 1)[-1]
    return name or repo_root


class DbRepoInventory:
    """Repo inventory over the registry table. Tenant rides every call."""

    def __init__(self, store: DbRepositoryRegistryStore) -> None:
        self._store = store

    @traced("routing.inventory.list")
    @timed("routing.inventory.list")
    async def list_repos(self, tenant_id: str) -> tuple[RepoEntry, ...]:
        """Return the snapshot in repo_root order. Empty store routes blind."""
        from inquest.registry.services import to_repo_entry

        details = await self._store.list_for_tenant(tenant_id)
        entries = tuple(to_repo_entry(item) for item in details)
        logger.debug("repo inventory listed tenant_id=%s entries=%d", tenant_id, len(entries))
        return entries

    @traced("routing.inventory.write")
    @timed("routing.inventory.write")
    async def add_or_update(self, tenant_id: str, entry: RepoEntry) -> None:
        """Upsert curated fields; mined state on the stored row is preserved."""
        from inquest.registry.model import RepositoryDetails
        from inquest.registry.services import stamp_details

        existing = await self._store.get(tenant_id, entry.repo_root)
        if existing is None:
            details = RepositoryDetails(
                tenant_id=tenant_id,
                repo_root=entry.repo_root,
                name=_display_name(entry.repo_root),
                services=tuple(entry.service_names),
                datasources=tuple(entry.datasource_ids),
                owns=tuple(entry.owns),
                aliases=tuple(entry.aliases),
                exposed_paths=tuple(entry.exposed_paths),
                summary=entry.summary,
                responsibilities=entry.responsibilities,
                workflows=entry.workflows,
            )
        else:
            details = existing.model_copy(
                update={
                    "services": tuple(entry.service_names),
                    "datasources": tuple(entry.datasource_ids),
                    "owns": tuple(entry.owns),
                    "aliases": tuple(entry.aliases),
                    "exposed_paths": tuple(entry.exposed_paths),
                    "summary": entry.summary,
                    "responsibilities": entry.responsibilities,
                    "workflows": entry.workflows,
                }
            )
        await self._store.record(stamp_details(details))
        logger.info(
            "repo inventory stored tenant_id=%s repo_root=%s services=%d",
            tenant_id,
            entry.repo_root,
            len(entry.service_names),
        )

    @traced("routing.inventory.write")
    @timed("routing.inventory.write")
    async def remove(self, tenant_id: str, repo_root: str) -> None:
        """Delete one capture by (tenant_id, repo_root). Unknown rows fail closed."""
        removed = await self._store.remove(tenant_id, repo_root)
        if not removed:
            raise RepoInventoryError(f"unknown repo root: {repo_root}")
        logger.info("repo inventory removed tenant_id=%s repo_root=%s", tenant_id, repo_root)


def _archive_file(source: Path, archive: Path) -> Path:
    """Move the consumed snapshot to the archive dir. Timestamped, never overwritten."""
    archive.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    dest = archive / f"{source.stem}-{stamp}{source.suffix or '.json'}"
    counter = 1
    while dest.exists():
        counter += 1
        dest = archive / f"{source.stem}-{stamp}-{counter}{source.suffix or '.json'}"
    dest.write_bytes(source.read_bytes())
    source.unlink()
    return dest


async def bootstrap_inventory_from_file(
    path: str | Path,
    *,
    archive_dir: str | Path,
    store: DbRepositoryRegistryStore,
    tenant_id: str,
) -> tuple[int, Path]:
    """Load a snapshot file into the database, then archive the file.

    Every entry is written through DbRepoInventory (merge semantics apply);
    only after all writes succeed is the source moved to archive_dir under a
    timestamped name that never collides. A corrupt snapshot fails closed
    with the file untouched — nothing is half-loaded, nothing is deleted.
    """
    source = Path(path)
    archive = Path(archive_dir)
    inventory = DbRepoInventory(store)
    entries = await StaticRepoInventory(source, tenant_id).list_repos(tenant_id)
    for entry in entries:
        await inventory.add_or_update(tenant_id, entry)
    dest = await run_blocking(_archive_file, source, archive)
    logger.info(
        "repo inventory bootstrapped tenant_id=%s entries=%d archived=%s",
        tenant_id,
        len(entries),
        dest.name,
    )
    return len(entries), dest


__all__ = ["DbRepoInventory", "bootstrap_inventory_from_file"]
