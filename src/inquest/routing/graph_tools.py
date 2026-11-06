"""Repo-graph reads. Pure functions over cached inventory plus route map.

Tenant scoping lives with the caller: every function reads only the rows it
is handed, never a store. Bounds are fixed; truncation is explicit in the
payload, never silent.
"""

from __future__ import annotations

import re

from inquest.code_intel.tokenizer import split_identifiers
from inquest.registry.model import RepositoryDetails
from inquest.registry.route_map import RouteMap
from inquest.routing.model import RepoEntry

_MAX_ROWS = 20
"""Per-tool row cap. Bounded prompts, never full estate dumps."""

_MAX_PATH_RESULTS = 20
"""Cap for path-search hits."""


def _stem(token: str) -> str:
    """Singularize a simple plural unless it ends in ss, us, or is."""
    if len(token) > 3 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def repos_list(entries: tuple[RepoEntry, ...]) -> list[dict[str, object]]:
    """Snapshot rows: repo_root, services, owns. No curated text, no aliases."""
    rows: list[dict[str, object]] = []
    for entry in sorted(entries, key=lambda item: item.repo_root)[:_MAX_ROWS]:
        rows.append(
            {
                "repo_root": entry.repo_root,
                "services": list(entry.service_names),
                "owns": list(entry.owns),
            }
        )
    return rows


def repos_get(entries: tuple[RepoEntry, ...], repo_root: str) -> dict[str, object]:
    """One entry projection. Unknown roots return a tool error, never None."""
    for entry in entries:
        if entry.repo_root == repo_root:
            return {
                "repo_root": entry.repo_root,
                "services": list(entry.service_names),
                "owns": list(entry.owns),
                "exposed_paths": list(entry.exposed_paths),
                "summary": entry.summary,
                "responsibilities": entry.responsibilities,
                "workflows": entry.workflows,
            }
    return {"error": f"unknown repo_root: {repo_root}"}


def owns_lookup(entries: tuple[RepoEntry, ...], noun: str) -> list[dict[str, object]]:
    """Repos owning a noun. Same stemming as the deterministic ranker."""
    wanted = {_stem(token) for token in split_identifiers(noun)}
    if not wanted:
        return []
    rows: list[dict[str, object]] = []
    for entry in sorted(entries, key=lambda item: item.repo_root):
        owned = {_stem(token) for term in entry.owns for token in split_identifiers(term)}
        if wanted & owned:
            rows.append({"repo_root": entry.repo_root, "owns": list(entry.owns)})
        if len(rows) >= _MAX_ROWS:
            break
    return rows


def services_list(route_map: RouteMap | None, repo: str = "") -> list[dict[str, object]]:
    """Route nodes, optionally filtered by repo alias. Empty map reads empty."""
    if route_map is None:
        return []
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
    return rows


def routes_by_path(route_map: RouteMap | None, path: str) -> list[dict[str, object]]:
    """Edges whose operations contain a path substring, plus owning servers."""
    if route_map is None or not path:
        return []
    needle = path.strip().casefold()
    rows: list[dict[str, object]] = []
    for edge in route_map.edges:
        hits = [op.path for op in edge.operations if needle in op.path.casefold()]
        if hits:
            rows.append(
                {
                    "consumer": edge.consumer,
                    "provider": edge.provider,
                    "grade": edge.grade,
                    "paths": hits[:_MAX_PATH_RESULTS],
                }
            )
        if len(rows) >= _MAX_ROWS:
            break
    return rows


def routes_neighbors(
    route_map: RouteMap | None, service: str, grade: str = ""
) -> list[dict[str, object]]:
    """Inbound plus outbound peers for one service key, with grade filter."""
    if route_map is None or not service:
        return []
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
    return rows


def edges_unresolved(
    details: tuple[RepositoryDetails, ...],
) -> list[dict[str, object]]:
    """UNRESOLVED connections grouped by logical target and reason."""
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
    return rows[:_MAX_ROWS]


_TOKEN_RE = re.compile(r"[a-z0-9]+")


def tables_for_repo(entries: tuple[RepoEntry, ...], repo_root: str) -> dict[str, object]:
    """Owned nouns for one repo. Unknown roots return a tool error."""
    for entry in entries:
        if entry.repo_root == repo_root:
            return {"repo_root": repo_root, "owns": list(entry.owns)}
    return {"error": f"unknown repo_root: {repo_root}"}


def tables_hubs(entries: tuple[RepoEntry, ...]) -> list[dict[str, object]]:
    """Owned nouns by fan-out: most-shared nouns first, bounded."""
    fan_in: dict[str, set[str]] = {}
    for entry in entries:
        for noun in entry.owns:
            fan_in.setdefault(noun.casefold(), set()).add(entry.repo_root)
    ranked = sorted(fan_in.items(), key=lambda item: (-len(item[1]), item[0]))
    return [
        {"noun": noun, "repos": sorted(roots), "fan_in": len(roots)}
        for noun, roots in ranked[:_MAX_ROWS]
    ]


__all__ = [
    "edges_unresolved",
    "owns_lookup",
    "repos_get",
    "repos_list",
    "routes_by_path",
    "routes_neighbors",
    "services_list",
    "tables_for_repo",
    "tables_hubs",
]
