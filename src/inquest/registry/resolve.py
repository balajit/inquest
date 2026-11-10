"""Registry resolution. Logical targets become repo anchors, never guesses.

The target index maps every known name — hosted services, library
provides coordinates, and curated aliases — to its repo root. Recompute
walks every stored row, so edges left UNRESOLVED by earlier captures flip
the moment their target arrives. Self-targets never resolve: a repo does
not depend on itself.
"""

from __future__ import annotations

from typing import Literal

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.registry.assembly import resolve_connections
from inquest.registry.model import RepositoryDetails
from inquest.registry.services import stamp_details

logger = get_logger(__name__)


def build_target_index(
    details: tuple[RepositoryDetails, ...],
) -> dict[str, str]:
    """Name to repo_root over services, provides, and aliases. First wins.

    Matching elsewhere is case-insensitive, so the index folds keys on the
    way in; collisions keep repo_root order (the same order the registry
    lists), never raise.
    """
    index: dict[str, str] = {}
    for row in sorted(details, key=lambda item: item.repo_root):
        for name in (*row.services, *row.provides, *row.aliases):
            folded = name.strip().casefold()
            if folded and folded not in index:
                index[folded] = row.repo_root
    return index


@traced("registry.resolve.recompute")
@timed("registry.resolve.recompute")
def _str_list(value: object) -> list[str]:
    """Recorded string lists. Non-lists read as empty, never raise."""
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return []


def refresh_kind(stored: RepositoryDetails, has_routes: bool) -> RepositoryDetails | None:
    """Promote or demote by route evidence. Asserted kinds never move.

    kind_source tracks provenance: asserted (curator override, kept),
    routes (promoted on a served endpoint), default (library until proven).
    Returns None when the kind already matches.
    """
    logger.debug("registry kind refresh requested repo_root=%s", stored.repo_root)
    evidence = dict(stored.evidence or {})
    if evidence.get("kind_source") == "asserted":
        return None
    kind: Literal["service", "library"] = "service" if has_routes else "library"
    source = "routes" if has_routes else "default"
    if stored.kind == kind and evidence.get("kind_source") == source:
        return None
    evidence["kind_source"] = source
    refreshed = stamp_details(stored.model_copy(update={"kind": kind, "evidence": evidence}))
    logger.debug(
        "registry kind refreshed repo_root=%s kind=%s source=%s",
        stored.repo_root,
        refreshed.kind,
        source,
    )
    return refreshed


def refresh_provisional_row(
    stored: RepositoryDetails,
    mined_services: tuple[str, ...],
    mined_datasources: tuple[str, ...],
    mined_provides: tuple[str, ...],
) -> RepositoryDetails | None:
    """Refresh mined fields of a provisional row. None when nothing changes.

    Fields diverging from their recorded mined values are curator-owned
    and kept; only untouched mined fields refresh. Self-root datasources
    are never legitimate, so they strip from both sides before comparing.
    Kind is untouched: refresh_kind owns it from route evidence.
    """
    logger.debug("registry row refresh requested repo_root=%s", stored.repo_root)
    evidence = dict(stored.evidence or {})
    if evidence.get("provisional") is not True:
        return None
    # Self-root scopes are never legitimate assertions: the old fallbacks
    # recorded the canonical root as mined, asserted, or both. Strip it
    # from both sides before comparing so phantoms always refresh.
    stored_datasources = [d for d in stored.datasources if d != stored.repo_root]
    recorded_datasources = [
        d for d in _str_list(evidence.get("mined_datasources")) if d != stored.repo_root
    ]
    update: dict[str, object] = {}
    if sorted(stored.services) == sorted(_str_list(evidence.get("mined_services"))):
        update["services"] = mined_services
    if sorted(stored_datasources) == sorted(recorded_datasources):
        update["datasources"] = mined_datasources
    if not stored.provides or sorted(stored.provides) == sorted(
        _str_list(evidence.get("mined_provides"))
    ):
        update["provides"] = mined_provides
    current = {
        "services": stored.services,
        "datasources": stored.datasources,
        "provides": stored.provides,
    }
    if all(update.get(key, current[key]) == current[key] for key in current):
        logger.debug("registry row refresh no-change repo_root=%s", stored.repo_root)
        return None
    evidence["mined_services"] = list(mined_services)
    evidence["mined_datasources"] = list(mined_datasources)
    evidence["mined_provides"] = list(mined_provides)
    update["evidence"] = evidence
    refreshed = stamp_details(stored.model_copy(update=update))
    logger.debug(
        "registry row refreshed repo_root=%s kind=%s services=%d",
        stored.repo_root,
        refreshed.kind,
        len(refreshed.services),
    )
    return refreshed


def resolve_registry(
    details: tuple[RepositoryDetails, ...],
) -> tuple[RepositoryDetails, ...]:
    """Re-resolve every row's edges against the full tenant index.

    Rows without edges pass through untouched (identity, not a copy), so
    callers can skip writes by digest comparison. Changed rows are
    re-stamped: the registry digest moves, the inventory digest moves only
    when routing-visible content changed.
    """
    logger.debug("registry resolve requested rows=%d", len(details))
    index = build_target_index(details)
    resolved: list[RepositoryDetails] = []
    changed = 0
    for row in details:
        if not row.external_services:
            resolved.append(row)
            continue
        others = {key: target for key, target in index.items() if target != row.repo_root}
        connections = resolve_connections(row.external_services, others)
        if any(
            new.status != old.status or new.reason != old.reason
            for new, old in zip(connections, row.external_services, strict=True)
        ):
            resolved.append(
                stamp_details(row.model_copy(update={"external_services": connections}))
            )
            changed += 1
        else:
            resolved.append(row)
    logger.debug("registry resolve recomputed rows=%d changed=%d", len(details), changed)
    return tuple(resolved)


def mark_adopted(stored: RepositoryDetails) -> RepositoryDetails:
    """Clear provisional on one eligible row and re-stamp. No eligibility check."""
    evidence = dict(stored.evidence or {})
    evidence["provisional"] = False
    return stamp_details(stored.model_copy(update={"evidence": evidence}))


def partition_adoptable(
    details: tuple[RepositoryDetails, ...],
    catalog_ids: set[str],
) -> tuple[list[RepositoryDetails], list[tuple[str, list[str]]]]:
    """Split rows into adopt-now versus blocked with reasons.

    Already-adopted rows report as blocked with ["already-adopted"]; callers
    that only care about work left drop that bucket silently.
    """
    adoptable: list[RepositoryDetails] = []
    blocked: list[tuple[str, list[str]]] = []
    for row in details:
        ok, reasons = adoption_eligible(row, catalog_ids)
        if ok:
            adoptable.append(row)
        else:
            blocked.append((row.repo_root, reasons))
    return adoptable, blocked


__all__ = [
    "adoption_eligible",
    "build_target_index",
    "mark_adopted",
    "partition_adoptable",
    "refresh_kind",
    "refresh_provisional_row",
    "resolve_registry",
]


def adoption_eligible(stored: RepositoryDetails, catalog_ids: set[str]) -> tuple[bool, list[str]]:
    """Whether a provisional row may auto-adopt. Reasons when not.

    High-confidence only: services present, no UNRESOLVED edges, and every
    associated datasource bound in the tenant catalog (or explicitly
    ignored on the row). Non-provisional rows report already-adopted.
    """
    evidence = dict(stored.evidence or {})
    if evidence.get("provisional") is not True:
        return False, ["already-adopted"]
    reasons: list[str] = []
    if not stored.services and not stored.provides:
        reasons.append("no-services")
    unresolved = sum(1 for edge in stored.external_services if edge.status != "RESOLVED")
    if unresolved:
        reasons.append(f"unresolved-edges:{unresolved}")
    if "unbound-datasource" not in set(stored.ignored_findings):
        unbound = sorted(set(stored.datasources) - catalog_ids)
        if unbound:
            reasons.append(f"unbound-datasources:{','.join(unbound)}")
    return (not reasons), reasons
