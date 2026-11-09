"""Tool scope discipline: narrow by default, bounded always.

Every graph tool the loop can call either requires scoping arguments
(datasource, repo, noun, path, service) or returns a hard-capped payload.
An unbounded, unscopeable read must never sit one tool call from a turn.
"""

from __future__ import annotations

import json

from inquest.registry.model import RepositoryDetails, ServiceConnection
from inquest.registry.route_map import RouteEdge, RouteMap, RouteNode, RouteOperation
from inquest.routing.model import RepoEntry
from inquest.routing.tools import graph_tool_names, routing_tools, run_graph_tool

_UNSCOPED_BOUND = 20
"""Legacy graph reads cap at _MAX_ROWS; the test pins the bound, not the constant."""


def _entries(count: int) -> tuple[RepoEntry, ...]:
    return tuple(
        RepoEntry(
            repo_root=f"shop/r{i:02d}",
            service_names=(f"handler-{i:02d}",),
            datasource_ids=("shop",),
            owns=(f"noun-{i:02d}",),
        )
        for i in range(count)
    )


def _route_map(count: int) -> RouteMap:
    return RouteMap(
        tenant_id="t",
        nodes=tuple(
            RouteNode(
                service=f"svc-{i:02d}",
                repo="shop",
                identity_grade="strong",
                exposed_paths=(f"/p{i:02d}",),
            )
            for i in range(count)
        ),
        edges=tuple(
            RouteEdge(
                consumer=f"svc-{i:02d}",
                provider="svc-00",
                grade="matched",
                operations=(RouteOperation(path=f"/p{i:02d}"),),
            )
            for i in range(count)
        ),
    )


def _required(name: str) -> list[str]:
    for tool in routing_tools():
        if tool.name == name:
            parameters = tool.parameters
            assert isinstance(parameters, dict)
            required = parameters.get("required")
            assert isinstance(required, list)
            return [str(item) for item in required]
    raise AssertionError(f"unknown tool: {name}")


def test_new_signals_tools_require_datasource_scope() -> None:
    """Hot/signals tools never run unscoped: datasource_id is required."""
    assert _required("datasources.signals") == ["datasource_id"]
    assert _required("tables.hot") == ["datasource_id"]
    assert (
        json.loads(
            run_graph_tool(
                "datasources.signals", '{"datasource_id": "shop"}', (), None, (), signals=None
            )
        )["error"]
        == "signals unavailable"
    )
    assert (
        json.loads(run_graph_tool("tables.hot", '{"datasource_id": "shop"}', (), None, ()))["error"]
        == "signals unavailable"
    )


def test_datasources_hot_returns_bounded_explicit_payload() -> None:
    """The unscoped hot list is capped and says so in the payload."""
    from inquest.routing.model import DatasourceRouteSignals

    signals = {f"db-{i:02d}": DatasourceRouteSignals(verified=True, hot=True) for i in range(25)}
    payload = json.loads(run_graph_tool("datasources.hot", "{}", (), None, (), signals=signals))
    assert payload["total"] == 25
    assert payload["truncated"] is True
    assert len(payload["datasources"]) == _UNSCOPED_BOUND


def _payload(name: str, arguments: str, **kwargs: object) -> dict[str, object]:
    from inquest.routing.tools import run_graph_tool as _run

    entries = kwargs.get("entries", ())
    route_map = kwargs.get("route_map")
    details = kwargs.get("details", ())
    signals = kwargs.get("signals")
    activity = kwargs.get("activity")
    assert isinstance(entries, tuple) and isinstance(details, tuple)
    raw: object = json.loads(
        _run(  # type: ignore[arg-type]
            name, arguments, entries, route_map, details, signals=signals, activity=activity
        )
    )
    assert isinstance(raw, dict)
    return raw


def test_legacy_tools_carry_explicit_truncation_flags() -> None:
    """Capped tools say so: truncated/total on every bounded payload."""
    listed = _payload("repos.list", "{}", entries=_entries(25))
    assert listed["total"] == 25 and listed["truncated"] is True
    assert len(listed["repos"]) == _UNSCOPED_BOUND  # type: ignore[arg-type]
    small = _payload("repos.list", "{}", entries=_entries(3))
    assert small["truncated"] is False and small["total"] == 3
    hubs = _payload("tables.hubs", "{}", entries=_entries(25))
    assert hubs["total"] == 25 and hubs["truncated"] is True
    assert len(hubs["hubs"]) == _UNSCOPED_BOUND  # type: ignore[arg-type]
    services = _payload("services.list", '{"repo": ""}', route_map=_route_map(25))
    assert services["total"] == 25 and services["truncated"] is True
    assert len(services["services"]) == _UNSCOPED_BOUND  # type: ignore[arg-type]
    by_path = _payload("routes.by_path", '{"path": "/p"}', route_map=_route_map(25))
    assert by_path["total"] == 25 and by_path["truncated"] is True
    assert len(by_path["routes"]) == _UNSCOPED_BOUND  # type: ignore[arg-type]
    neighbors = _payload("routes.neighbors", '{"service": "svc-00"}', route_map=_route_map(25))
    assert neighbors["total"] == 25 and neighbors["truncated"] is True
    assert len(neighbors["neighbors"]) == _UNSCOPED_BOUND  # type: ignore[arg-type]
    owned = _payload("owns.lookup", '{"noun": "noun"}', entries=_entries(25))
    assert owned["total"] == 25 and owned["truncated"] is True
    assert len(owned["repos"]) == _UNSCOPED_BOUND  # type: ignore[arg-type]
    details = tuple(
        RepositoryDetails(
            tenant_id="t",
            repo_root=f"shop/r{i:02d}",
            name=f"r{i:02d}",
            services=(f"handler-{i:02d}",),
            datasources=("shop",),
            external_services=(
                ServiceConnection(
                    from_repo_root=f"shop/r{i:02d}",
                    to_logical="ghost",
                    via="config",
                    status="UNRESOLVED",
                    reason=f"unresolved-{i:02d}",
                ),
            ),
        )
        for i in range(25)
    )
    unresolved = _payload("edges.unresolved", "{}", details=details)
    assert unresolved["total"] == 25 and unresolved["truncated"] is True
    assert len(unresolved["edges"]) == _UNSCOPED_BOUND  # type: ignore[arg-type]
    wide = _payload(
        "tables.for_repo",
        '{"repo_root": "shop/wide"}',
        entries=(
            RepoEntry(
                repo_root="shop/wide",
                service_names=("wide-handler",),
                datasource_ids=("shop",),
                owns=tuple(f"noun-{i:02d}" for i in range(25)),
            ),
        ),
    )
    assert wide["total"] == 25 and wide["truncated"] is True
    assert len(wide["owns"]) == _UNSCOPED_BOUND  # type: ignore[arg-type]


def test_every_graph_tool_is_narrow_or_explicitly_bounded() -> None:
    """No tool is both unscopeable and silent: scope or truncated/total, always."""
    scoped = {
        "repos.get",
        "owns.lookup",
        "routes.by_path",
        "routes.neighbors",
        "tables.for_repo",
        "datasources.signals",
        "tables.hot",
    }
    for name in graph_tool_names():
        if name in scoped:
            assert _required(name), f"{name} must require scope"
    # services.list, repos.list, tables.hubs, edges.unresolved, and datasources.hot
    # leave scope optional and read bounded with explicit flags (pinned above).


def test_tables_hot_unknown_datasource_errors_in_band() -> None:
    """A scoped read for an unknown datasource errors, never an empty list."""
    from inquest.routing.model import DatasourceRouteSignals

    payload = _payload(
        "tables.hot",
        '{"datasource_id": "ghost"}',
        activity={"shop": {}},
        signals={"shop": DatasourceRouteSignals(verified=True, hot=True)},
    )
    assert payload == {"error": "unknown datasource: ghost"}
