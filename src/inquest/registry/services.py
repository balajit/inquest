"""Registry assembly. Pure projections plus content digests, no I/O."""

from __future__ import annotations

import hashlib
import json

from inquest.registry.model import RepositoryDetails, RepositoryRegistry
from inquest.routing.model import RepoEntry
from inquest.routing.services import inventory_digest


def _canonical(value: object) -> str:
    """Stable JSON for digesting. Sorted keys, no whitespace surprises."""
    return json.dumps(value, sort_keys=True)


def _connections_canonical(details: RepositoryDetails) -> list[dict[str, object]]:
    """Connection rows in rank-free canonical order. Secrets must already be redacted.

    Evidence is included so provenance edits (config-key rotation, span
    corrections) move the registry digest without touching routing.
    """
    return [
        {
            "to_qualified": connection.to_qualified,
            "to_logical": connection.to_logical,
            "via": connection.via,
            "paths": sorted(connection.paths),
            "status": connection.status,
            "reason": connection.reason,
            "evidence": connection.evidence,
        }
        for connection in sorted(
            details.external_services, key=lambda item: (item.to_logical, item.via)
        )
    ]


def registry_content_digest(details: RepositoryDetails) -> str:
    """Digest the full details including connections and redacted evidence.

    Stale captures and provenance edits show up here; routing sees only the
    inventory digest. Callers must redact secrets before stamping.
    """
    canonical = _canonical(
        {
            "repo_root": details.repo_root,
            "name": details.name,
            "kind": details.kind,
            "services": sorted(details.services),
            "provides": sorted(details.provides),
            "datasources": sorted(details.datasources),
            "owns": sorted(details.owns),
            "exposed_paths": sorted(details.exposed_paths),
            "aliases": sorted(details.aliases),
            "summary": details.summary,
            "responsibilities": details.responsibilities,
            "workflows": details.workflows,
            "connections": _connections_canonical(details),
            "source_revision": details.source_revision,
            "evidence": details.evidence,
        }
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def to_repo_entry(details: RepositoryDetails) -> RepoEntry:
    """Project registry details to the router-facing inventory row."""
    return RepoEntry(
        repo_root=details.repo_root,
        kind=details.kind,
        service_names=details.services,
        provides=details.provides,
        datasource_ids=details.datasources,
        owns=details.owns,
        exposed_paths=details.exposed_paths,
        aliases=details.aliases,
        summary=details.summary,
        responsibilities=details.responsibilities,
        workflows=details.workflows,
    )


def stamp_details(details: RepositoryDetails) -> RepositoryDetails:
    """Attach both digests: router projection plus full registry content."""
    entry = to_repo_entry(details)
    return details.model_copy(
        update={
            "inventory_digest": inventory_digest((entry,)),
            "registry_digest": registry_content_digest(details),
        }
    )


def registry_digest(repositories: tuple[RepositoryDetails, ...]) -> str:
    """Digest the ordered registry. Entries sort by repo_root, never silently."""
    ordered = sorted(repositories, key=lambda item: item.repo_root)
    canonical = _canonical(
        [{"repo_root": item.repo_root, "registry_digest": item.registry_digest} for item in ordered]
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def assemble_registry(
    tenant_id: str, repositories: tuple[RepositoryDetails, ...]
) -> RepositoryRegistry:
    """Build the tenant registry in repo_root order with a pinned digest."""
    ordered = tuple(sorted(repositories, key=lambda item: item.repo_root))
    return RepositoryRegistry(
        tenant_id=tenant_id, repositories=ordered, digest=registry_digest(ordered)
    )


__all__ = [
    "assemble_registry",
    "registry_content_digest",
    "registry_digest",
    "stamp_details",
    "to_repo_entry",
]
