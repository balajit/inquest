"""Repo-graph MCP server. Both transports, same handlers, no grants yet.

Exposes the graph-read tools over JSON-RPC: stdio for spawned
use and SSE for networked use. Tenant scoping rides a required
`tenant_id` argument on every tool; there are intentionally no
capability grants or audit logging here yet — that is a later task.
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from collections.abc import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from inquest.code_intel.tables import TableActivity
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.registry.model import RepositoryDetails
from inquest.routing.cache import RouteMapCachePort
from inquest.routing.evidence import TableEvidence, evidence_from_snapshot
from inquest.routing.model import DatasourceSignalsPort, RepoInventoryPort
from inquest.routing.signals import SnapshotRowReader
from inquest.routing.tools import graph_tool_names, routing_tools, run_graph_tool
from inquest.runtime.signals import activity_from_snapshot

logger = get_logger(__name__)

_MCP_VERSION = "2024-11-05"
"""Negotiated protocol version both transports announce."""

_SUBMIT_NAME = "submit_repo_ranking"
"""Judge-terminal tool; never exposed to external agents."""


def mcp_tool_defs() -> list[dict[str, object]]:
    """MCP tool surface: the graph reads, each with a required tenant_id."""
    defs: list[dict[str, object]] = []
    for tool in routing_tools():
        if tool.name == _SUBMIT_NAME:
            continue
        schema = tool.parameters if isinstance(tool.parameters, dict) else {}
        raw_properties = schema.get("properties")
        properties: dict[str, object] = (
            dict(raw_properties) if isinstance(raw_properties, dict) else {}
        )
        properties["tenant_id"] = {
            "type": "string",
            "description": "Owning tenant; scopes every read.",
        }
        raw_required = schema.get("required")
        required: list[str] = (
            [str(item) for item in raw_required] if isinstance(raw_required, list) else []
        )
        if "tenant_id" not in required:
            required.append("tenant_id")
        defs.append(
            {
                "name": tool.name,
                "description": tool.description,
                "inputSchema": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
            }
        )
    return defs


class RepoGraphMcpServer:
    """Handler seam for both transports. Reads only, tenant-scoped per call."""

    def __init__(
        self,
        inventory: RepoInventoryPort,
        route_map_cache: RouteMapCachePort | None = None,
        registry_details: tuple[RepositoryDetails, ...] = (),
        signals: DatasourceSignalsPort | None = None,
        snapshots: SnapshotRowReader | None = None,
    ) -> None:
        self._inventory = inventory
        self._route_map_cache = route_map_cache
        self._registry_details = registry_details
        self._signals = signals
        self._snapshots = snapshots

    @traced("routing.mcp.list_tools")
    @timed("routing.mcp.list_tools")
    async def list_tools(self) -> list[dict[str, object]]:
        """Tool surface. Schema only, never estate data."""
        logger.debug("mcp list tools requested")
        defs = mcp_tool_defs()
        logger.info("mcp list tools completed count=%d", len(defs))
        return defs

    @traced("routing.mcp.call_tool")
    @timed("routing.mcp.call_tool")
    async def call_tool(self, tenant_id: str, name: str, arguments: dict[str, object]) -> str:
        """Run one graph read over cached rows. Bounded JSON text back."""
        logger.debug("mcp tool call requested tenant_id=%s tool=%s", tenant_id, name)
        if not tenant_id:
            return json.dumps({"error": "tenant_id is required"})
        if name not in graph_tool_names():
            logger.warning("mcp unknown tool tenant_id=%s tool=%s", tenant_id, name[:64])
            return json.dumps({"error": f"unknown tool: {name}"})
        entries = await self._inventory.list_repos(tenant_id)
        route_map = None
        if self._route_map_cache is not None:
            try:
                route_map = await self._route_map_cache.get(tenant_id)
            except Exception:
                logger.exception("mcp cache fault tenant_id=%s", tenant_id)
                route_map = None
        details = tuple(item for item in self._registry_details if item.tenant_id == tenant_id)
        tool_signals = None
        if self._signals is not None:
            try:
                tool_signals = await self._signals.signals_for_tenant(tenant_id)
            except Exception:
                logger.exception("mcp signals fault tenant_id=%s", tenant_id)
                tool_signals = None
        tool_activity: dict[str, dict[str, TableActivity]] = {}
        tool_evidence: dict[str, dict[str, TableEvidence]] = {}
        if self._snapshots is not None:
            for datasource_id in sorted(
                {datasource for entry in entries for datasource in entry.datasource_ids}
            ):
                try:
                    snapshot = await self._snapshots.aget(tenant_id, datasource_id)
                except Exception:
                    logger.exception(
                        "mcp snapshot fault tenant_id=%s datasource_id=%s",
                        tenant_id,
                        datasource_id,
                    )
                    continue
                if snapshot is not None:
                    tool_activity[datasource_id] = activity_from_snapshot(snapshot)
                    tool_evidence[datasource_id] = evidence_from_snapshot(snapshot)
        try:
            result = run_graph_tool(
                name,
                json.dumps(arguments),
                entries,
                route_map,
                details,
                signals=tool_signals,
                activity=tool_activity or None,
                evidence=tool_evidence or None,
            )
        except Exception:
            logger.exception("mcp tool fault tenant_id=%s tool=%s", tenant_id, name)
            raise
        logger.info("mcp tool call completed tenant_id=%s tool=%s", tenant_id, name)
        return result


async def dispatch_request(server: RepoGraphMcpServer, payload: object) -> dict[str, object] | None:
    """Route one JSON-RPC message. None means notification, no reply."""

    def _error(request_id: object | None, code: int, message: str) -> dict[str, object]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }

    def _ok(request_id: object | None, result: object) -> dict[str, object]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    if not isinstance(payload, dict):
        return _error(None, -32700, "parse error")
    method = payload.get("method")
    request_id = payload.get("id")
    if not isinstance(method, str):
        return _error(request_id, -32600, "invalid request")
    params = payload.get("params")
    if params is not None and not isinstance(params, dict):
        return _error(request_id, -32602, "params must be an object")
    args: dict[str, object] = params or {}
    if method == "initialize":
        return _ok(
            request_id,
            {
                "protocolVersion": _MCP_VERSION,
                "serverInfo": {"name": "inquest-repo-graph", "version": "0.1.0"},
                "capabilities": {"tools": {}},
            },
        )
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "tools/list":
        return _ok(request_id, {"tools": await server.list_tools()})
    if method == "tools/call":
        name = args.get("name")
        raw_arguments = args.get("arguments", {})
        if not isinstance(name, str) or not isinstance(raw_arguments, dict):
            return _error(request_id, -32602, "name and arguments are required")
        tenant_id = raw_arguments.get("tenant_id", "")
        if not isinstance(tenant_id, str):
            return _error(request_id, -32602, "tenant_id must be a string")
        rest = {key: value for key, value in raw_arguments.items() if key != "tenant_id"}
        text = await server.call_tool(tenant_id, name, rest)
        return _ok(request_id, {"content": [{"type": "text", "text": text}]})
    return _error(request_id, -32601, f"unknown method: {method}")


def serve_stdio(server: RepoGraphMcpServer) -> None:
    """Serve JSON-RPC over stdin/stdout, one message per line."""

    async def _run() -> None:
        loop = asyncio.get_running_loop()
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                return
            line = line.strip()
            if not line:
                continue
            try:
                payload: object = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                error_response = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "parse error"},
                }
                sys.stdout.write(json.dumps(error_response) + "\n")
                sys.stdout.flush()
                continue
            try:
                response = await dispatch_request(server, payload)
            except Exception:
                logger.exception("mcp stdio handler fault")
                continue
            if response is None:
                continue
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()

    asyncio.run(_run())


def build_sse_app(server: RepoGraphMcpServer) -> FastAPI:
    """Build the FastAPI SSE app: GET /sse opens a stream, POST /messages answers."""
    app = FastAPI(title="inquest-repo-graph")
    streams: dict[str, asyncio.Queue[str | None]] = {}

    @app.get("/sse")
    async def _sse(request: Request) -> StreamingResponse:
        session_id = uuid.uuid4().hex
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        streams[session_id] = queue

        async def _events() -> AsyncIterator[str]:
            yield f"event: endpoint\ndata: /messages?session_id={session_id}\n\n"
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=15.0)
                    except TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    if item is None:
                        break
                    yield f"event: message\ndata: {item}\n\n"
            finally:
                streams.pop(session_id, None)

        return StreamingResponse(_events(), media_type="text/event-stream")

    @app.post("/messages")
    async def _messages(request: Request) -> JSONResponse:
        session_id = request.query_params.get("session_id", "")
        queue = streams.get(session_id)
        if queue is None:
            return JSONResponse({"error": "unknown session"}, status_code=404)
        try:
            payload: object = await request.json()
        except (json.JSONDecodeError, ValueError):
            return JSONResponse({"error": "parse error"}, status_code=400)
        try:
            response = await dispatch_request(server, payload)
        except Exception:
            logger.exception("mcp sse handler fault")
            return JSONResponse({"error": "handler fault"}, status_code=500)
        if response is None:
            return JSONResponse({}, status_code=202)
        await queue.put(json.dumps(response))
        return JSONResponse({}, status_code=202)

    return app


__all__ = [
    "RepoGraphMcpServer",
    "build_sse_app",
    "dispatch_request",
    "mcp_tool_defs",
    "serve_stdio",
]
