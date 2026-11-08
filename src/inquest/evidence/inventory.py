"""Static repo inventory. Reads the operator snapshot; bootstrap and offline use only.

Live serving reads and writes go through DbRepoInventory (routing/inventory.py),
backed by the repository_registry table. This file-backed store remains for
bootstrapping a tenant from an operator snapshot (see bootstrap_inventory_from_file,
which archives the file after loading) and for offline harnesses such as the
benchmark runner. It is not on any serving path.
"""

from __future__ import annotations

import json
from pathlib import Path

from inquest.foundation.http.core.blocking import run_blocking
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.routing.model import RepoEntry, RepoInventoryError

logger = get_logger(__name__)


def _read_envelope(path: Path) -> dict[str, object]:
    """Parse the snapshot file. Corrupt files fail closed, never partial."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise RepoInventoryError(f"repo inventory unreadable: {path}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("repos"), list):
        raise RepoInventoryError(f"repo inventory malformed: {path}")
    return payload


def _read_entries(path: Path) -> list[RepoEntry]:
    """Validate snapshot rows. Corrupt rows fail closed, never partial."""
    payload = _read_envelope(path)
    try:
        repos = payload["repos"]
        assert isinstance(repos, list)
        return [RepoEntry.model_validate(item) for item in repos]
    except (ValueError, AssertionError) as exc:
        raise RepoInventoryError(f"repo inventory malformed: {path}") from exc


def _write_entries(path: Path, entries: list[RepoEntry]) -> None:
    """Persist rows in canonical form, preserving the envelope. Single writer."""
    payload = _read_envelope(path)
    payload["repos"] = [entry.model_dump(mode="json") for entry in entries]
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


class StaticRepoInventory:
    """File-backed inventory for operator snapshots and offline harnesses.

    Not a serving store: onboarding and routing use DbRepoInventory.
    The file is bound to one tenant at construction; per-call tenants
    must match or the call fails closed. Sync disk via the bridge.
    """

    def __init__(self, path: str | Path, tenant_id: str) -> None:
        self._path = Path(path)
        self._tenant_id = tenant_id

    def _check_tenant(self, tenant_id: str) -> None:
        """The file holds one tenant's snapshot. Cross-tenant calls fail closed."""
        if tenant_id != self._tenant_id:
            raise RepoInventoryError(f"inventory tenant mismatch: {tenant_id}")

    @traced("routing.inventory.list")
    @timed("routing.inventory.list")
    async def list_repos(self, tenant_id: str) -> tuple[RepoEntry, ...]:
        """Return the snapshot in stored order. File is the tenant's inventory."""
        self._check_tenant(tenant_id)
        entries = await run_blocking(_read_entries, self._path)
        logger.debug("repo inventory listed tenant_id=%s entries=%d", tenant_id, len(entries))
        return tuple(entries)

    @traced("routing.inventory.write")
    @timed("routing.inventory.write")
    async def add_or_update(self, tenant_id: str, entry: RepoEntry) -> None:
        """Upsert one entry keyed by (tenant_id, repo_root). Offline and bootstrap use only."""
        self._check_tenant(tenant_id)
        entries = await run_blocking(_read_entries, self._path)
        kept = [item for item in entries if item.repo_root != entry.repo_root]
        kept.append(entry)
        await run_blocking(_write_entries, self._path, kept)
        logger.info(
            "repo inventory stored tenant_id=%s repo_root=%s services=%d",
            tenant_id,
            entry.repo_root,
            len(entry.service_names),
        )

    @traced("routing.inventory.write")
    @timed("routing.inventory.write")
    async def remove(self, tenant_id: str, repo_root: str) -> None:
        """Delete one entry by (tenant_id, repo_root). Offline use only; unknown rows fail."""
        self._check_tenant(tenant_id)
        entries = await run_blocking(_read_entries, self._path)
        kept = [item for item in entries if item.repo_root != repo_root]
        if len(kept) == len(entries):
            raise RepoInventoryError(f"unknown repo root: {repo_root}")
        await run_blocking(_write_entries, self._path, kept)
        logger.info("repo inventory removed tenant_id=%s repo_root=%s", tenant_id, repo_root)


__all__ = ["StaticRepoInventory"]
