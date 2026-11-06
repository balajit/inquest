"""Routing tool schemas plus the in-process dispatcher.

Schemas are data only, never estate reads. The dispatcher runs pure
graph reads over the cached snapshot the caller hands in and returns
bounded JSON text for the tool-result message.
"""

from __future__ import annotations

import json

from inquest.foundation.llm.core.model import LlmTool
from inquest.registry.model import RepositoryDetails
from inquest.registry.route_map import RouteMap
from inquest.routing import graph_tools
from inquest.routing.model import RepoEntry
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
    "List snapshot repos with services and owns. No curated text.",
    {"properties": {"type": "object", "properties": {}}},
    [],
)
REPOS_GET_TOOL = _tool(
    "repos.get",
    "One repo projection with curated summary plus paths. Unknown roots error.",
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
    "Route nodes with controllers and exposed paths, optionally per repo.",
    {"repo": {"type": "string"}},
    [],
)
ROUTES_BY_PATH_TOOL = _tool(
    "routes.by_path",
    "Edges whose operations contain a path substring.",
    {"path": {"type": "string"}},
    ["path"],
)
ROUTES_NEIGHBORS_TOOL = _tool(
    "routes.neighbors",
    "Inbound plus outbound peers for one service key.",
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
) -> str:
    """Run one graph read over cached rows. Bounded JSON, never extraction."""
    try:
        args: object = json.loads(arguments or "{}")
    except (json.JSONDecodeError, ValueError):
        return json.dumps({"error": "unparseable arguments"})
    if not isinstance(args, dict):
        return json.dumps({"error": "unparseable arguments"})
    if name == "repos.list":
        return json.dumps({"repos": graph_tools.repos_list(entries)})
    if name == "repos.get":
        root = args.get("repo_root")
        if not isinstance(root, str) or not root:
            return json.dumps({"error": "repo_root is required"})
        return json.dumps(graph_tools.repos_get(entries, root))
    if name == "owns.lookup":
        noun = args.get("noun")
        if not isinstance(noun, str) or not noun:
            return json.dumps({"error": "noun is required"})
        return json.dumps({"repos": graph_tools.owns_lookup(entries, noun)})
    if name == "services.list":
        repo = args.get("repo", "")
        if not isinstance(repo, str):
            return json.dumps({"error": "repo must be a string"})
        return json.dumps({"services": graph_tools.services_list(route_map, repo)})
    if name == "routes.by_path":
        path = args.get("path")
        if not isinstance(path, str) or not path:
            return json.dumps({"error": "path is required"})
        return json.dumps({"routes": graph_tools.routes_by_path(route_map, path)})
    if name == "routes.neighbors":
        service = args.get("service")
        if not isinstance(service, str) or not service:
            return json.dumps({"error": "service is required"})
        grade = args.get("grade", "")
        if not isinstance(grade, str):
            return json.dumps({"error": "grade must be a string"})
        return json.dumps({"neighbors": graph_tools.routes_neighbors(route_map, service, grade)})
    if name == "edges.unresolved":
        return json.dumps({"edges": graph_tools.edges_unresolved(details)})
    if name == "tables.for_repo":
        root = args.get("repo_root")
        if not isinstance(root, str) or not root:
            return json.dumps({"error": "repo_root is required"})
        return json.dumps(graph_tools.tables_for_repo(entries, root))
    if name == "tables.hubs":
        return json.dumps({"hubs": graph_tools.tables_hubs(entries)})
    return json.dumps({"error": f"unknown tool: {name}"})


__all__ = [
    "EDGES_UNRESOLVED_TOOL",
    "OWNS_LOOKUP_TOOL",
    "REPOS_GET_TOOL",
    "REPOS_LIST_TOOL",
    "ROUTES_BY_PATH_TOOL",
    "ROUTES_NEIGHBORS_TOOL",
    "SERVICES_LIST_TOOL",
    "TABLES_FOR_REPO_TOOL",
    "TABLES_HUBS_TOOL",
    "graph_tool_names",
    "routing_tools",
    "run_graph_tool",
]
