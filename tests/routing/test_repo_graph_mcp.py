"""Repo-graph MCP server tests: surface, dispatch, tenant scope, transports."""

from __future__ import annotations

import asyncio
import io
import json

import pytest

from inquest.routing.mcp_server import (
    RepoGraphMcpServer,
    build_sse_app,
    dispatch_request,
    mcp_tool_defs,
    serve_stdio,
)


class _TenantInventory:
    """Inventory fake keyed by tenant. Same port, isolated snapshots."""

    def __init__(self, rows: dict[str, tuple[object, ...]]) -> None:
        self._rows = rows

    async def list_repos(self, tenant_id: str) -> tuple[object, ...]:
        return self._rows.get(tenant_id, ())

    async def add_or_update(self, entry: object) -> None:
        raise NotImplementedError

    async def remove(self, repo_root: str) -> None:
        raise NotImplementedError


def _entry(root: str = "shop/checkout") -> object:
    from inquest.routing.model import RepoEntry

    return RepoEntry(
        repo_root=root,
        service_names=("checkout-handler",),
        datasource_ids=("checkout",),
        owns=("orders",),
        summary="takes payment for orders",
    )


def _server() -> RepoGraphMcpServer:
    return RepoGraphMcpServer(_TenantInventory({"t": (_entry(),)}))


def _run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


def test_tool_surface_excludes_submit_and_requires_tenant() -> None:
    """Twelve graph reads, no terminal submit; tenant_id required on each."""
    defs = mcp_tool_defs()
    names = [item["name"] for item in defs]
    assert len(names) == 12
    assert "submit_repo_ranking" not in names
    assert "repos.list" in names and "owns.lookup" in names
    for item in defs:
        schema = item["inputSchema"]
        assert "tenant_id" in schema["properties"]
        assert "tenant_id" in schema["required"]


def test_dispatch_initialize_and_unknown_method() -> None:
    """Handshake announces the version; unknown methods error, never hang."""
    response = _run(
        dispatch_request(_server(), {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    )
    assert response["result"]["protocolVersion"] == "2024-11-05"
    notify = _run(
        dispatch_request(_server(), {"jsonrpc": "2.0", "method": "notifications/initialized"})
    )
    assert notify is None
    unknown = _run(dispatch_request(_server(), {"jsonrpc": "2.0", "id": 2, "method": "nope"}))
    assert unknown["error"]["code"] == -32601
    garbage = _run(dispatch_request(_server(), [1, 2]))
    assert garbage["error"]["code"] == -32700


def test_dispatch_lists_tools_and_calls_one() -> None:
    """tools/list returns the surface; tools/call runs reads over cached rows."""
    listed = _run(dispatch_request(_server(), {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
    assert len(listed["result"]["tools"]) == 12
    called = _run(
        dispatch_request(
            _server(),
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "owns.lookup",
                    "arguments": {"tenant_id": "t", "noun": "orders"},
                },
            },
        )
    )
    text = called["result"]["content"][0]["text"]
    assert "shop/checkout" in text
    missing_tenant = _run(
        dispatch_request(
            _server(),
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "repos.list", "arguments": {}},
            },
        )
    )
    assert "tenant_id" in missing_tenant["result"]["content"][0]["text"]
    unknown_tool = _run(
        dispatch_request(
            _server(),
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "nope", "arguments": {"tenant_id": "t"}},
            },
        )
    )
    assert "unknown tool" in unknown_tool["result"]["content"][0]["text"]


def test_tool_calls_are_tenant_scoped() -> None:
    """One tenant's rows never leak into another tenant's tool answer."""
    server = RepoGraphMcpServer(
        _TenantInventory({"t1": (_entry("shop/one"),), "t2": (_entry("shop/two"),)})
    )
    first = _run(server.call_tool("t1", "repos.list", {}))
    second = _run(server.call_tool("t2", "repos.list", {}))
    assert "shop/one" in first and "shop/two" not in first
    assert "shop/two" in second and "shop/one" not in second
    assert "shop/" not in _run(server.call_tool("t9", "repos.list", {}))


def test_stdio_serves_initialize_and_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stdio loop answers handshake plus list, then exits cleanly on EOF."""
    script = (
        '{"jsonrpc": "2.0", "id": 1, "method": "initialize"}\n'
        '{"jsonrpc": "2.0", "id": 2, "method": "tools/list"}\n'
        "not json\n"
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(script))
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    serve_stdio(_server())
    lines = [json.loads(line) for line in out.getvalue().strip().split("\n")]
    assert lines[0]["result"]["protocolVersion"] == "2024-11-05"
    assert len(lines[1]["result"]["tools"]) == 12
    assert lines[2]["error"]["code"] == -32700


def test_sse_round_trip_over_session() -> None:
    """GET /sse opens a session; POST /messages answers on that stream."""
    from fastapi.testclient import TestClient

    app = build_sse_app(_server())
    client = TestClient(app)
    poster = TestClient(app)
    with client.stream("GET", "/sse") as stream:
        raw = stream.iter_lines()

        def _next_line() -> str:
            for line in raw:
                if line != "":
                    return line
            raise StopIteration

        head = _next_line()
        assert head.startswith("event: endpoint")
        data = _next_line()
        assert data.startswith("data: /messages?session_id=")
        session = data.split("session_id=")[1]
        posted = poster.post(
            f"/messages?session_id={session}",
            json={
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "repos.get",
                    "arguments": {"tenant_id": "t", "repo_root": "shop/checkout"},
                },
            },
        )
        assert posted.status_code == 202
        kind = _next_line()
        assert kind == "event: message"
        body = _next_line()
        payload = json.loads(body.removeprefix("data: "))
        assert payload["id"] == 7
        assert "shop/checkout" in payload["result"]["content"][0]["text"]


def test_sse_rejects_unknown_session() -> None:
    """POSTs without a live stream fail closed with 404, never dispatch."""
    from fastapi.testclient import TestClient

    client = TestClient(build_sse_app(_server()))
    response = client.post(
        "/messages?session_id=nope",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert response.status_code == 404


def test_call_tool_serves_signals_when_wired() -> None:
    """A wired signals port answers hot/signals tools; unwired reads unavailable."""
    from inquest.routing.model import DatasourceRouteSignals
    from tests.doubles.routing_ports import ScriptedDatasourceSignals

    wired_signals = ScriptedDatasourceSignals()
    wired_signals.seed("checkout", DatasourceRouteSignals(verified=True, hot=True))
    wired = RepoGraphMcpServer(_TenantInventory({"t": (_entry(),)}), signals=wired_signals)
    known = json.loads(
        _run(wired.call_tool("t", "datasources.signals", {"datasource_id": "checkout"}))
    )
    assert known == {
        "datasource_id": "checkout",
        "verified": True,
        "hot": True,
        "reasons": ["verified", "hot"],
    }
    hot = json.loads(_run(wired.call_tool("t", "datasources.hot", {})))
    assert hot["total"] == 1 and hot["truncated"] is False
    assert [row["datasource_id"] for row in hot["datasources"]] == ["checkout"]
    bare = _run(_server().call_tool("t", "datasources.signals", {"datasource_id": "checkout"}))
    assert json.loads(bare) == {"error": "signals unavailable"}
