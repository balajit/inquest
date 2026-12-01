"""Repo-graph reads. Pure functions over cached inventory plus route map.

Tenant scoping lives with the caller: every function reads only the rows it
is handed, never a store. Bounds are fixed; truncation is explicit in the
payload, never silent.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from inquest.code_intel.tables import TableActivity
from inquest.code_intel.tokenizer import split_identifiers
from inquest.registry.model import RepositoryDetails
from inquest.registry.route_map import RouteEdge, RouteMap
from inquest.routing.evidence import TableEvidence
from inquest.routing.model import DatasourceRouteSignals, LiveDataRead, LiveDataStatus, RepoEntry
from inquest.runtime.signals import hot_tables

_MAX_ROWS = 20
"""Per-tool row cap. Bounded prompts, never full estate dumps."""

_MAX_PATH_RESULTS = 20
"""Cap for path-search hits."""


def _stem(token: str) -> str:
    """Singularize a simple plural unless it ends in ss, us, or is."""
    if len(token) > 3 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def repos_list(entries: tuple[RepoEntry, ...]) -> dict[str, object]:
    """Snapshot rows: repo_root, kind, services, owns. Bounded with an explicit flag."""
    rows: list[dict[str, object]] = []
    for entry in sorted(entries, key=lambda item: item.repo_root):
        rows.append(
            {
                "repo_root": entry.repo_root,
                "kind": entry.kind,
                "services": list(entry.service_names),
                "owns": list(entry.owns),
            }
        )
        if len(rows) >= _MAX_ROWS:
            break
    return {"repos": rows, "truncated": len(rows) < len(entries), "total": len(entries)}


def repos_get(entries: tuple[RepoEntry, ...], repo_root: str) -> dict[str, object]:
    """One entry projection. Unknown roots return a tool error, never None."""
    for entry in entries:
        if entry.repo_root == repo_root:
            return {
                "repo_root": entry.repo_root,
                "kind": entry.kind,
                "services": list(entry.service_names),
                "provides": list(entry.provides),
                "owns": list(entry.owns),
                "exposed_paths": list(entry.exposed_paths),
                "summary": entry.summary,
                "responsibilities": entry.responsibilities,
                "workflows": entry.workflows,
            }
    return {"error": f"unknown repo_root: {repo_root}"}


def owns_lookup(entries: tuple[RepoEntry, ...], noun: str) -> dict[str, object]:
    """Repos owning a noun. Same stemming as the deterministic ranker; bounded with a flag."""
    wanted = {_stem(token) for token in split_identifiers(noun)}
    if not wanted:
        return {"repos": [], "truncated": False, "total": 0}
    rows: list[dict[str, object]] = []
    for entry in sorted(entries, key=lambda item: item.repo_root):
        owned = {_stem(token) for term in entry.owns for token in split_identifiers(term)}
        if wanted & owned:
            rows.append({"repo_root": entry.repo_root, "owns": list(entry.owns)})
        if len(rows) >= _MAX_ROWS:
            break
    total = sum(
        1
        for entry in entries
        if wanted & {_stem(token) for term in entry.owns for token in split_identifiers(term)}
    )
    return {"repos": rows, "truncated": len(rows) < total, "total": total}


def services_list(
    route_map: RouteMap | None,
    repo: str = "",
    *,
    route_map_status: LiveDataStatus = "unavailable",
) -> dict[str, object]:
    """Route nodes, optionally filtered by repo alias. Bounded with an explicit flag.

    ``route_map_status`` carries the caller's availability verdict for the
    ``None`` case (``unavailable`` or ``not_configured``); a present map is
    always reported ``available_with_data`` or ``available_empty`` from its
    own rows, never inferred from this parameter.
    """
    if route_map is None:
        status: LiveDataStatus = (
            route_map_status
            if route_map_status in ("unavailable", "not_configured", "stale_revision")
            else "unavailable"
        )
        return {"services": [], "truncated": False, "total": 0, "status": status}
    rows: list[dict[str, object]] = []
    for node in sorted(route_map.nodes, key=lambda item: item.service):
        if repo and node.repo != repo:
            continue
        rows.append(
            {
                "service": node.service,
                "repo": node.repo,
                "identity_grade": node.identity_grade,
                "controllers": list(node.controllers),
                "exposed_paths": list(node.exposed_paths),
                "labels": list(node.labels),
            }
        )
        if len(rows) >= _MAX_ROWS:
            break
    total = sum(1 for node in route_map.nodes if not repo or node.repo == repo)
    return {
        "services": rows,
        "truncated": len(rows) < total,
        "total": total,
        "status": "available_with_data" if total else "available_empty",
        "route_map_digest": route_map.digest,
    }


def routes_by_path(
    route_map: RouteMap | None,
    path: str,
    *,
    route_map_status: LiveDataStatus = "unavailable",
) -> dict[str, object]:
    """Edges whose operations contain a path substring, bounded with an explicit flag."""
    if route_map is None or not path:
        status: LiveDataStatus = (
            route_map_status
            if route_map_status in ("unavailable", "not_configured", "stale_revision")
            else "unavailable"
        )
        if route_map is not None and not path:
            return {"routes": [], "truncated": False, "total": 0, "status": "available_empty"}
        return {"routes": [], "truncated": False, "total": 0, "status": status}
    needle = path.strip().casefold()
    matches: list[tuple[RouteEdge, list[str]]] = [
        (edge, hits)
        for edge in route_map.edges
        for hits in ([op.path for op in edge.operations if needle in op.path.casefold()],)
        if hits
    ]
    rows: list[dict[str, object]] = []
    any_edge_truncated = False
    operation_matches_total = 0
    for edge, hits in matches:
        operation_matches_total += len(hits)
        edge_truncated = len(hits) > _MAX_PATH_RESULTS
        any_edge_truncated = any_edge_truncated or edge_truncated
        if len(rows) < _MAX_ROWS:
            rows.append(
                {
                    "consumer": edge.consumer,
                    "provider": edge.provider,
                    "grade": edge.grade,
                    "paths": hits[:_MAX_PATH_RESULTS],
                    "paths_total": len(hits),
                    "paths_truncated": edge_truncated,
                }
            )
    total = len(matches)
    return {
        "routes": rows,
        "truncated": len(rows) < total or any_edge_truncated,
        "total": total,
        "operation_matches_total": operation_matches_total,
        "status": "available_with_data" if total else "available_empty",
        "route_map_digest": route_map.digest,
    }


def routes_neighbors(
    route_map: RouteMap | None,
    service: str,
    grade: str = "",
    *,
    route_map_status: LiveDataStatus = "unavailable",
) -> dict[str, object]:
    """Inbound plus outbound peers for one service key, bounded with an explicit flag."""
    if route_map is None or not service:
        status: LiveDataStatus = (
            route_map_status
            if route_map_status in ("unavailable", "not_configured", "stale_revision")
            else "unavailable"
        )
        if route_map is not None and not service:
            return {"neighbors": [], "truncated": False, "total": 0, "status": "available_empty"}
        return {"neighbors": [], "truncated": False, "total": 0, "status": status}
    rows: list[dict[str, object]] = []
    for edge in route_map.edges:
        if grade and edge.grade != grade:
            continue
        if edge.consumer == service:
            rows.append({"direction": "outbound", "peer": edge.provider, "grade": edge.grade})
        elif edge.provider == service:
            rows.append({"direction": "inbound", "peer": edge.consumer, "grade": edge.grade})
        if len(rows) >= _MAX_ROWS:
            break
    total = sum(
        1
        for edge in route_map.edges
        if (not grade or edge.grade == grade)
        and (edge.consumer == service or edge.provider == service)
    )
    return {
        "neighbors": rows,
        "truncated": len(rows) < total,
        "total": total,
        "status": "available_with_data" if total else "available_empty",
        "route_map_digest": route_map.digest,
    }


def edges_unresolved(
    details: tuple[RepositoryDetails, ...],
) -> dict[str, object]:
    """UNRESOLVED connections grouped by logical target and reason, bounded with a flag."""
    grouped: dict[tuple[str, str], list[str]] = {}
    for item in details:
        for edge in item.external_services:
            if edge.status != "UNRESOLVED":
                continue
            key = (edge.to_logical, edge.reason)
            grouped.setdefault(key, []).append(item.repo_root)
    rows: list[dict[str, object]] = [
        {"to_logical": target, "reason": reason, "repos": sorted(roots)[:_MAX_ROWS]}
        for (target, reason), roots in sorted(grouped.items())
    ]
    capped = rows[:_MAX_ROWS]
    return {"edges": capped, "truncated": len(rows) > len(capped), "total": len(rows)}


_TOKEN_RE = re.compile(r"[a-z0-9]+")


def tables_for_repo(entries: tuple[RepoEntry, ...], repo_root: str) -> dict[str, object]:
    """Owned nouns for one repo, bounded with a flag. Unknown roots return a tool error."""
    for entry in entries:
        if entry.repo_root == repo_root:
            owns = list(entry.owns)
            capped = owns[:_MAX_ROWS]
            return {
                "repo_root": repo_root,
                "owns": capped,
                "truncated": len(owns) > len(capped),
                "total": len(owns),
            }
    return {"error": f"unknown repo_root: {repo_root}"}


def tables_hubs(entries: tuple[RepoEntry, ...]) -> dict[str, object]:
    """Owned nouns by fan-out: most-shared first, bounded with an explicit flag."""
    fan_in: dict[str, set[str]] = {}
    for entry in entries:
        for noun in entry.owns:
            fan_in.setdefault(noun.casefold(), set()).add(entry.repo_root)
    ranked = sorted(fan_in.items(), key=lambda item: (-len(item[1]), item[0]))
    rows = [{"noun": noun, "repos": sorted(roots), "fan_in": len(roots)} for noun, roots in ranked]
    capped = rows[:_MAX_ROWS]
    return {"hubs": capped, "truncated": len(rows) > len(capped), "total": len(rows)}


def _signal_reasons(known: DatasourceRouteSignals) -> list[str]:
    """Firing signals in consult order: verified leads, hot breaks ties."""
    reasons: list[str] = []
    if known.verified:
        reasons.append("verified")
    if known.hot:
        reasons.append("hot")
    return reasons


def datasource_signals(
    signals: Mapping[str, DatasourceRouteSignals] | None, datasource_id: str
) -> dict[str, object]:
    """Verified plus hot for one datasource. Unknown ids read unsigned, never silent."""
    if not datasource_id:
        return {"error": "datasource_id is required"}
    if signals is None:
        return {"error": "signals unavailable"}
    known = signals.get(datasource_id)
    if known is None:
        return {"datasource_id": datasource_id, "verified": False, "hot": False, "reasons": []}
    return {
        "datasource_id": datasource_id,
        "verified": known.verified,
        "hot": known.hot,
        "reasons": _signal_reasons(known),
    }


def datasources_hot(signals: Mapping[str, DatasourceRouteSignals] | None) -> dict[str, object]:
    """Hot datasources first, bounded with an explicit truncation flag."""
    if signals is None:
        return {"error": "signals unavailable"}
    rows = [
        {
            "datasource_id": datasource_id,
            "verified": known.verified,
            "hot": known.hot,
            "reasons": _signal_reasons(known),
        }
        for datasource_id, known in sorted(signals.items())
        if known.verified or known.hot
    ]
    capped = rows[:_MAX_ROWS]
    return {"datasources": capped, "truncated": len(rows) > len(capped), "total": len(rows)}


def tables_hot(
    activity: Mapping[str, dict[str, TableActivity]] | None,
    datasource_id: str,
    schema: str = "",
    evidence: Mapping[str, TableEvidence] | None = None,
    availability: Mapping[str, LiveDataRead] | None = None,
) -> dict[str, object]:
    """Hottest tables for one datasource, bounded with an explicit truncation flag."""
    if not datasource_id:
        return {"error": "datasource_id is required"}
    if activity is None:
        return {"error": "signals unavailable"}
    tables = activity.get(datasource_id)
    if tables is None:
        return {"error": f"unknown datasource: {datasource_id}"}
    if schema:
        prefix = schema.casefold() + "."
        tables = {
            key: signal for key, signal in tables.items() if key.casefold().startswith(prefix)
        }
    payload = hot_tables(tables)
    rows = payload.get("tables")
    if evidence and isinstance(rows, list):
        enriched: list[dict[str, object]] = []
        for row in rows:
            if not isinstance(row, dict):
                enriched.append(row)
                continue
            key = str(row.get("table", "")).casefold()
            found = evidence.get(key)
            if found is None:
                enriched.append(row)
                continue
            enriched.append(
                {
                    **row,
                    "row_count": found.row_count,
                    "outcome": found.outcome,
                    "stage": found.stage,
                }
            )
        payload = {**payload, "tables": enriched}
    result: dict[str, object] = {"datasource_id": datasource_id, "schema": schema, **payload}
    if availability:
        result["availability"] = {
            key: value.model_dump(exclude_defaults=True) for key, value in availability.items()
        }
    return result


__all__ = [
    "datasource_signals",
    "datasources_hot",
    "edges_unresolved",
    "owns_lookup",
    "repos_get",
    "repos_list",
    "routes_by_path",
    "routes_neighbors",
    "services_list",
    "tables_for_repo",
    "tables_hot",
    "tables_hubs",
]
