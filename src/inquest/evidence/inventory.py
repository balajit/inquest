"""Static repo inventory. Reads the operator snapshot; onboarding writes through here."""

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
    """File-backed inventory for the operator snapshot. Sync disk via the bridge."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    @traced("routing.inventory.list")
    @timed("routing.inventory.list")
    async def list_repos(self, tenant_id: str) -> tuple[RepoEntry, ...]:
        """Return the snapshot in stored order. File is the tenant's inventory."""
        entries = await run_blocking(_read_entries, self._path)
        logger.debug("repo inventory listed tenant_id=%s entries=%d", tenant_id, len(entries))
        return tuple(entries)

    @traced("routing.inventory.write")
    @timed("routing.inventory.write")
    async def add_or_update(self, entry: RepoEntry) -> None:
        """Upsert one entry keyed by repo_root. Onboarding writes through here."""
        entries = await run_blocking(_read_entries, self._path)
        kept = [item for item in entries if item.repo_root != entry.repo_root]
        kept.append(entry)
        await run_blocking(_write_entries, self._path, kept)
        logger.info(
            "repo inventory stored repo_root=%s services=%d",
            entry.repo_root,
            len(entry.service_names),
        )

    @traced("routing.inventory.write")
    @timed("routing.inventory.write")
    async def remove(self, repo_root: str) -> None:
        """Delete one entry by repo_root. Unknown roots fail closed."""
        entries = await run_blocking(_read_entries, self._path)
        kept = [item for item in entries if item.repo_root != repo_root]
        if len(kept) == len(entries):
            raise RepoInventoryError(f"unknown repo root: {repo_root}")
        await run_blocking(_write_entries, self._path, kept)
        logger.info("repo inventory removed repo_root=%s", repo_root)


__all__ = ["StaticRepoInventory"]
