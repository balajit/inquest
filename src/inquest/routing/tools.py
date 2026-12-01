"""Routing tool schemas plus the in-process dispatcher.

Schemas are data only, never estate reads. The dispatcher runs pure
graph reads over the cached snapshot the caller hands in and returns
bounded JSON text for the tool-result message.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from inquest.code_intel.tables import TableActivity
from inquest.foundation.llm.core.model import LlmTool
from inquest.registry.model import RepositoryDetails
from inquest.registry.route_map import RouteMap
from inquest.routing import graph_tools
from inquest.routing.evidence import TableEvidence
from inquest.routing.model import DatasourceRouteSignals, LiveDataRead, LiveDataStatus, RepoEntry
from inquest.routing.prompt import SUBMIT_TOOL


def _tool(
    name: str, description: str, properties: dict[str, object], required: list[str]
) -> LlmTool:
    """Build one function schema. No estate data, never tenant-specific."""
    return LlmTool(
        name=name,
        description=description,
        parameters={
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    )


REPOS_LIST_TOOL = _tool(
    "repos.list",
    "List snapshot repos with kind, services and owns. No curated text.",
    {"properties": {"type": "object", "properties": {}}},
    [],
)
REPOS_GET_TOOL = _tool(
    "repos.get",
    "One repo projection with kind, provides, curated summary plus paths. Unknown roots error.",
    {"repo_root": {"type": "string"}},
    ["repo_root"],
)
OWNS_LOOKUP_TOOL = _tool(
    "owns.lookup",
    "Repos owning a table, queue, or API noun. Same stemming as ranking.",
    {"noun": {"type": "string"}},
    ["noun"],
)
SERVICES_LIST_TOOL = _tool(
    "services.list",
    "Route nodes with controllers and exposed paths, optionally per repo. "
    "Result carries a status field: available_with_data/available_empty mean the "
    "route map was read; unavailable/not_configured mean it was not — never "
    "infer availability from row count.",
    {"repo": {"type": "string"}},
    [],
)
ROUTES_BY_PATH_TOOL = _tool(
    "routes.by_path",
    "Edges whose operations contain a path substring. Result carries a status "
    "field: unavailable/not_configured mean the route map could not be read, "
    "distinct from available_empty (read succeeded, no matches). Each row's "
    "paths_truncated and the top-level truncated flag can be true even when "
    "every matching edge was returned: one edge can carry more matching paths "
    "than fit in one row. operation_matches_total is the exact count of "
    "matching operations across all edges, when known.",
    {"path": {"type": "string"}},
    ["path"],
)
ROUTES_NEIGHBORS_TOOL = _tool(
    "routes.neighbors",
    "Inbound plus outbound peers for one service key. Result carries a status "
    "field: unavailable/not_configured mean the route map could not be read, "
    "distinct from available_empty (read succeeded, no peers).",
    {
        "service": {"type": "string"},
        "grade": {"type": "string"},
    },
    ["service"],
)
EDGES_UNRESOLVED_TOOL = _tool(
    "edges.unresolved",
    "UNRESOLVED connections grouped by logical target and reason.",
    {"properties": {"type": "object", "properties": {}}},
    [],
)
TABLES_FOR_REPO_TOOL = _tool(
    "tables.for_repo",
    "Owned nouns for one repo. Unknown roots error.",
    {"repo_root": {"type": "string"}},
    ["repo_root"],
)
TABLES_HUBS_TOOL = _tool(
    "tables.hubs",
    "Owned nouns by fan-out, most-shared first.",
    {"properties": {"type": "object", "properties": {}}},
    [],
)
DATASOURCES_SIGNALS_TOOL = _tool(
    "datasources.signals",
    "Verified plus hot for one datasource, with firing reasons.",
    {"datasource_id": {"type": "string"}},
    ["datasource_id"],
)
DATASOURCES_HOT_TOOL = _tool(
    "datasources.hot",
    "Hot datasources with reasons, bounded.",
    {"properties": {"type": "object", "properties": {}}},
    [],
)
TABLES_HOT_TOOL = _tool(
    "tables.hot",
    "Hottest tables for one datasource, bounded with reasons.",
    {"datasource_id": {"type": "string"}, "schema": {"type": "string"}},
    ["datasource_id"],
)

_GRAPH_TOOLS = (
    REPOS_LIST_TOOL,
    REPOS_GET_TOOL,
    OWNS_LOOKUP_TOOL,
    SERVICES_LIST_TOOL,
    ROUTES_BY_PATH_TOOL,
    ROUTES_NEIGHBORS_TOOL,
    EDGES_UNRESOLVED_TOOL,
    TABLES_FOR_REPO_TOOL,
    TABLES_HUBS_TOOL,
    DATASOURCES_SIGNALS_TOOL,
    DATASOURCES_HOT_TOOL,
    TABLES_HOT_TOOL,
)


def routing_tools() -> tuple[LlmTool, ...]:
    """Full R6 tool set: graph reads plus the terminal submit."""
    return (*_GRAPH_TOOLS, SUBMIT_TOOL)


def graph_tool_names() -> tuple[str, ...]:
    """Graph-read names. Submit is terminal, never a graph read."""
    return tuple(tool.name for tool in _GRAPH_TOOLS)


def run_graph_tool(
    name: str,
    arguments: str,
    entries: tuple[RepoEntry, ...],
    route_map: RouteMap | None,
    details: tuple[RepositoryDetails, ...] = (),
    signals: Mapping[str, DatasourceRouteSignals] | None = None,
    activity: Mapping[str, dict[str, TableActivity]] | None = None,
    evidence: Mapping[str, Mapping[str, TableEvidence]] | None = None,
    availability: Mapping[str, LiveDataRead] | None = None,
    route_map_status: LiveDataStatus = "unavailable",
) -> str:
    """Run one graph read over cached rows. Bounded JSON, never extraction.

    ``route_map_status`` is the caller's availability verdict for a missing
    route map (``unavailable`` or ``not_configured``); it never overrides a
    present map's own row-derived status.
    """
    try:
        args: object = json.loads(arguments or "{}")
    except (json.JSONDecodeError, ValueError):
        return json.dumps({"error": "unparseable arguments"})
    if not isinstance(args, dict):
        return json.dumps({"error": "unparseable arguments"})
    if name == "repos.list":
        return json.dumps(graph_tools.repos_list(entries))
    if name == "repos.get":
        root = args.get("repo_root")
        if not isinstance(root, str) or not root:
            return json.dumps({"error": "repo_root is required"})
        return json.dumps(graph_tools.repos_get(entries, root))
    if name == "owns.lookup":
        noun = args.get("noun")
        if not isinstance(noun, str) or not noun:
            return json.dumps({"error": "noun is required"})
        return json.dumps(graph_tools.owns_lookup(entries, noun))
    if name == "services.list":
        repo = args.get("repo", "")
        if not isinstance(repo, str):
            return json.dumps({"error": "repo must be a string"})
        return json.dumps(
            graph_tools.services_list(route_map, repo, route_map_status=route_map_status)
        )
    if name == "routes.by_path":
        path = args.get("path")
        if not isinstance(path, str) or not path:
            return json.dumps({"error": "path is required"})
        return json.dumps(
            graph_tools.routes_by_path(route_map, path, route_map_status=route_map_status)
        )
    if name == "routes.neighbors":
        service = args.get("service")
        if not isinstance(service, str) or not service:
            return json.dumps({"error": "service is required"})
        grade = args.get("grade", "")
        if not isinstance(grade, str):
            return json.dumps({"error": "grade must be a string"})
        return json.dumps(
            graph_tools.routes_neighbors(
                route_map, service, grade, route_map_status=route_map_status
            )
        )
    if name == "edges.unresolved":
        return json.dumps(graph_tools.edges_unresolved(details))
    if name == "tables.for_repo":
        root = args.get("repo_root")
        if not isinstance(root, str) or not root:
            return json.dumps({"error": "repo_root is required"})
        return json.dumps(graph_tools.tables_for_repo(entries, root))
    if name == "tables.hubs":
        return json.dumps(graph_tools.tables_hubs(entries))
    if name == "datasources.signals":
        datasource_id = args.get("datasource_id")
        if not isinstance(datasource_id, str) or not datasource_id:
            return json.dumps({"error": "datasource_id is required"})
        return json.dumps(graph_tools.datasource_signals(signals, datasource_id))
    if name == "datasources.hot":
        return json.dumps(graph_tools.datasources_hot(signals))
    if name == "tables.hot":
        datasource_id = args.get("datasource_id")
        if not isinstance(datasource_id, str) or not datasource_id:
            return json.dumps({"error": "datasource_id is required"})
        schema = args.get("schema", "")
        if not isinstance(schema, str):
            return json.dumps({"error": "schema must be a string"})
        table_evidence = evidence.get(datasource_id) if evidence else None
        return json.dumps(
            graph_tools.tables_hot(
                activity,
                datasource_id,
                schema,
                table_evidence,
                {
                    key: value
                    for key, value in (availability or {}).items()
                    if key == datasource_id or key.startswith(f"{datasource_id}:")
                },
            )
        )
    return json.dumps({"error": f"unknown tool: {name}"})


__all__ = [
    "DATASOURCES_HOT_TOOL",
    "DATASOURCES_SIGNALS_TOOL",
    "EDGES_UNRESOLVED_TOOL",
    "OWNS_LOOKUP_TOOL",
    "REPOS_GET_TOOL",
    "REPOS_LIST_TOOL",
    "ROUTES_BY_PATH_TOOL",
    "ROUTES_NEIGHBORS_TOOL",
    "SERVICES_LIST_TOOL",
    "TABLES_FOR_REPO_TOOL",
    "TABLES_HOT_TOOL",
    "TABLES_HUBS_TOOL",
    "graph_tool_names",
    "routing_tools",
    "run_graph_tool",
]
