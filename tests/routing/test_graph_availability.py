"""CXT-01 regression: graph-read availability is explicit, never inferred from rows."""

from __future__ import annotations

import json

from inquest.registry.route_map import RouteEdge, RouteMap, RouteNode, RouteOperation
from inquest.routing import graph_tools
from inquest.routing.model import RepoEntry
from inquest.routing.tools import (
    ROUTES_BY_PATH_TOOL,
    ROUTES_NEIGHBORS_TOOL,
    SERVICES_LIST_TOOL,
    run_graph_tool,
)


def _populated_map() -> RouteMap:
    return RouteMap(
        tenant_id="t",
        nodes=(
            RouteNode(
                service="checkout",
                repo="shop/checkout",
                identity_grade="firm",
                controllers=("CheckoutController",),
                exposed_paths=("/v1/checkout",),
            ),
        ),
        edges=(
            RouteEdge(
                consumer="checkout",
                provider="payments",
                grade="matched",
                operations=(RouteOperation(method="POST", path="/v1/checkout"),),
            ),
        ),
        digest="map-digest-1",
    )


def test_missing_route_map_is_unavailable_not_empty_success() -> None:
    """CXT-01 #1: route_map=None reports unavailable/not_configured, never a bare empty success."""
    for fn, args in (
        (graph_tools.services_list, (None,)),
        (graph_tools.routes_by_path, (None, "checkout")),
        (graph_tools.routes_neighbors, (None, "checkout")),
    ):
        result = fn(*args, route_map_status="not_configured")  # type: ignore[arg-type]
        assert result["status"] == "not_configured"
        assert result["total"] == 0
        assert result["truncated"] is False

        result = fn(*args, route_map_status="unavailable")  # type: ignore[arg-type]
        assert result["status"] == "unavailable"


def test_populated_map_with_no_matching_rows_is_available_empty() -> None:
    """CXT-01 #2: a real, successfully loaded map with zero matches is available_empty."""
    route_map = _populated_map()
    result = graph_tools.routes_by_path(route_map, "no-such-path")
    assert result["status"] == "available_empty"
    assert result["total"] == 0
    assert result["route_map_digest"] == "map-digest-1"


def test_populated_map_with_rows_is_available_with_data() -> None:
    """CXT-01 #3: a populated map returns available_with_data and keeps existing fields."""
    route_map = _populated_map()
    result = graph_tools.services_list(route_map)
    assert result["status"] == "available_with_data"
    assert result["total"] == 1
    assert result["truncated"] is False
    assert result["route_map_digest"] == "map-digest-1"
    assert result["services"][0]["service"] == "checkout"


def test_truncation_preserves_status_and_counts() -> None:
    """CXT-01 #4: truncated results retain both status and exact total/truncation."""
    many_nodes = tuple(
        RouteNode(service=f"svc-{i}", repo="shop/checkout", identity_grade="firm")
        for i in range(25)
    )
    route_map = RouteMap(tenant_id="t", nodes=many_nodes, edges=(), digest="big-map")
    result = graph_tools.services_list(route_map)
    assert result["status"] == "available_with_data"
    assert result["truncated"] is True
    assert result["total"] == 25
    assert len(result["services"]) == 20


def test_dispatcher_serializes_status_unchanged() -> None:
    """CXT-01 #5: status survives JSON round trip through run_graph_tool unchanged."""
    entries: tuple[RepoEntry, ...] = ()
    payload = json.loads(
        run_graph_tool(
            "services.list",
            "{}",
            entries,
            None,
            route_map_status="not_configured",
        )
    )
    assert payload["status"] == "not_configured"
    payload = json.loads(
        run_graph_tool(
            "routes.by_path",
            json.dumps({"path": "checkout"}),
            entries,
            _populated_map(),
        )
    )
    assert payload["status"] == "available_with_data"
    assert payload["route_map_digest"] == "map-digest-1"


def test_tool_descriptions_warn_against_treating_unavailable_as_no_match() -> None:
    """CXT-01 #6: tool contracts explicitly warn the model, not just the prompt."""
    for tool in (SERVICES_LIST_TOOL, ROUTES_BY_PATH_TOOL, ROUTES_NEIGHBORS_TOOL):
        assert "status" in tool.description
        assert "unavailable" in tool.description


def test_system_prompt_warns_against_treating_unavailable_as_no_match() -> None:
    """CXT-01 #6: the system prompt states the same contract."""
    from inquest.routing.prompt import SYSTEM_PROMPT

    assert "stale_revision" in SYSTEM_PROMPT
    assert "does not exist" in SYSTEM_PROMPT
