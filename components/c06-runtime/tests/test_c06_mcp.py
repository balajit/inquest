"""C06 MCP seam tests: registry, result coercion, adapter mapping, retry."""

from __future__ import annotations

import asyncio

import pytest

from inquest.foundation.mcp import (
    McpExecutionError,
    McpTransport,
    map_mcp_error,
)
from inquest.foundation.resiliency import AuthFailedError, FailureKind, ResiliencyError
from inquest.runtime.config import DiagnosticQueryConfig
from inquest.runtime.db import DatabaseDialect
from inquest.runtime.mcp import (
    CrystalAdapter,
    McpQueryResult,
    McpServerEntry,
    McpServerKind,
    McpServerRegistry,
    McpUnconfiguredError,
    OrdsAdapter,
    SqlclAdapter,
    execute_with_retry,
    rows_from_text,
)
from tests.doubles import assert_mcp_port_contract
from tests.doubles.mcp_ports import DbErrorMcpQuery, FailingMcpQuery, ScriptedMcpQuery


def _entry(**overrides: object) -> McpServerEntry:
    fields: dict[str, object] = {
        "name": "pg-t",
        "kind": McpServerKind.CRYSTAL,
        "dialect": DatabaseDialect.POSTGRESQL,
        "transport": McpTransport.STDIO,
        "endpoint": "docker",
        "tenant_id": "t",
        "datasource_id": "shop",
    }
    fields.update(overrides)
    return McpServerEntry(**fields)  # type: ignore[arg-type]


def _fast_config(**overrides: object) -> DiagnosticQueryConfig:
    fields: dict[str, object] = {
        "timeout_s": 5.0,
        "max_attempts": 3,
        "base_delay_s": 0.0,
        "jitter_s": 0.0,
    }
    fields.update(overrides)
    return DiagnosticQueryConfig(**fields)  # type: ignore[arg-type]


def test_registry_prefers_exact_match() -> None:
    """Exact tenant+datasource wins; nothing configured raises."""
    registry = McpServerRegistry(
        [
            _entry(name="shared", tenant_id="*", datasource_id="shop"),
            _entry(name="exact", tenant_id="t", datasource_id="shop"),
        ]
    )
    assert registry.resolve("t", "shop", DatabaseDialect.POSTGRESQL).name == "exact"
    assert registry.resolve("other", "shop", DatabaseDialect.POSTGRESQL).name == "shared"
    with pytest.raises(McpUnconfiguredError):
        registry.resolve("t", "missing", DatabaseDialect.POSTGRESQL)
    with pytest.raises(McpUnconfiguredError):
        registry.resolve("t", "shop", DatabaseDialect.ORACLE)


def test_rows_from_text_shapes() -> None:
    """JSON arrays and Python-repr payloads parse; prose becomes one blob row."""
    assert rows_from_text('[{"a": 1, "b": "x"}]') == ({"a": 1, "b": "x"},)
    assert rows_from_text("[{'a': 1, 'b': None}]") == ({"a": 1, "b": None},)
    assert rows_from_text("") == ()
    assert rows_from_text("   ") == ()
    blob = rows_from_text("just some text")
    assert blob == ({"output": "just some text"},)
    nested = rows_from_text('{"rows": [{"a": 2}]}')
    assert nested == ({"a": 2},)


def test_map_mcp_error_taxonomy() -> None:
    """Auth blocks, timeouts retry, DB verdicts fail fast as data-shaped errors."""
    assert isinstance(map_mcp_error("Error: password authentication failed", "s"), AuthFailedError)
    assert isinstance(map_mcp_error("Error: relation does not exist", "s"), McpExecutionError)
    mapped = map_mcp_error("Error: query timed out after 30 seconds", "s")
    assert isinstance(mapped, ResiliencyError) and mapped.kind is FailureKind.TIMEOUT
    mapped = map_mcp_error("Error: connection refused", "s")
    assert isinstance(mapped, ResiliencyError) and mapped.kind is FailureKind.UNAVAILABLE


def test_crystal_adapter_maps_text_results() -> None:
    """Python-repr rows parse to rows; Error text raises without retry."""

    async def _ok(tool: str, args: object) -> object:
        from inquest.foundation.mcp import McpToolResult

        _ = (tool, args)
        return McpToolResult(content_text="[{'id': 1}]")

    async def _bad(tool: str, args: object) -> object:
        from inquest.foundation.mcp import McpToolResult

        _ = (tool, args)
        return McpToolResult(content_text='Error: relation "x" does not exist', is_error=True)

    ok = asyncio.run(CrystalAdapter(_ok).execute_text("SELECT 1", 5.0))  # type: ignore[arg-type]
    assert ok.rows == ({"id": 1},)
    with pytest.raises(McpExecutionError):
        asyncio.run(CrystalAdapter(_bad).execute_text("SELECT 1", 5.0))  # type: ignore[arg-type]


def test_ords_and_sqlcl_adapters_use_their_tools() -> None:
    """ORDS passes the pool; SQLcl connects once then runs."""
    seen: list[tuple[str, object]] = []

    async def _caller(tool: str, args: object) -> object:
        from inquest.foundation.mcp import McpToolResult

        seen.append((tool, args))
        return McpToolResult(content_text="[]")

    asyncio.run(OrdsAdapter(_caller, "SHOP").execute_text("SELECT 1", 5.0))  # type: ignore[arg-type]
    assert seen[0][0] == "sql_run"
    assert seen[0][1] == {"sql": "SELECT 1", "database": "SHOP"}
    seen.clear()
    sqlcl = SqlclAdapter(_caller, "shopdb")  # type: ignore[arg-type]
    asyncio.run(sqlcl.execute_text("SELECT 1", 5.0))
    asyncio.run(sqlcl.execute_text("SELECT 2", 5.0))
    connects = [call for call in seen if call[0] == "connect"]
    assert len(connects) == 1
    assert [call for call in seen if call[0] == "run-sql"]


def test_retry_succeeds_then_stops() -> None:
    """Flaky unavailable recovers; attempts counted."""
    calls = {"n": 0}
    result = asyncio.run(
        execute_with_retry(
            _FlakyPort(calls),
            "SELECT 1",
            _fast_config(),
            "s",  # type: ignore[arg-type]
        )
    )
    assert result.rows == ({"a": 1},)
    assert calls["n"] == 3


class _FlakyPort:
    def __init__(self, calls: dict[str, int]) -> None:
        self._calls = calls

    async def execute_text(self, sql: str, timeout_s: float) -> McpQueryResult:
        _ = (sql, timeout_s)
        self._calls["n"] += 1
        if self._calls["n"] < 3:
            raise ResiliencyError(FailureKind.UNAVAILABLE, "down")
        return McpQueryResult(rows=({"a": 1},))


def test_retry_exhaustion_raises() -> None:
    """Budget spent means a loud typed failure, never a miss."""
    with pytest.raises(ResiliencyError):
        asyncio.run(
            execute_with_retry(
                FailingMcpQuery(),
                "SELECT 1",
                _fast_config(),
                "s",  # type: ignore[arg-type]
            )
        )


def test_retry_never_retries_auth_or_deterministic() -> None:
    """Auth and DB verdicts fail on the first attempt."""
    from inquest.foundation.resiliency import AuthFailedError as _Auth

    class _Denied:
        calls = 0

        async def execute_text(self, sql: str, timeout_s: float) -> McpQueryResult:
            _ = (sql, timeout_s)
            type(self).calls += 1
            raise _Auth("bad credentials")

    config = _fast_config(max_attempts=5)
    with pytest.raises(AuthFailedError):
        asyncio.run(execute_with_retry(_Denied(), "SELECT 1", config, "s"))  # type: ignore[arg-type]
    assert _Denied.calls == 1
    with pytest.raises(McpExecutionError):
        asyncio.run(
            execute_with_retry(
                DbErrorMcpQuery('Error: relation "x" does not exist'),  # type: ignore[arg-type]
                "SELECT 1",
                config,
                "s",
            )
        )


def test_contract_holds_for_scripted() -> None:
    """Shared MCP contract passes for the scripted fake."""
    assert_mcp_port_contract(lambda: ScriptedMcpQuery({"a": 1}))


class _FakeSseServer:
    """Minimal SSE server speaking CRLF frames like the live Crystal image."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self._streams: list[asyncio.StreamWriter] = []
        self._server: asyncio.AbstractServer | None = None
        self._shutdown: asyncio.Event | None = None
        self.port = 0

    async def start(self) -> int:
        self._shutdown = asyncio.Event()
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        address = self._server.sockets[0].getsockname()
        self.port = int(address[1])
        return self.port

    async def stop(self) -> None:
        assert self._server is not None
        assert self._shutdown is not None
        # Release the held-open GET streams first: wait_closed() below only
        # fires once every connection detaches.
        self._shutdown.set()
        for stream in self._streams:
            try:
                stream.close()
            except (OSError, RuntimeError):
                pass
        self._server.close()
        await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        lines = head.decode().split("\r\n")
        method, target, _ = lines[0].split(" ")
        length = 0
        for line in lines[1:]:
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1].strip())
        body = (await reader.readexactly(length)).decode() if length else ""
        if method == "GET" and target == "/sse":
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                b"Transfer-Encoding: chunked\r\nConnection: keep-alive\r\n\r\n"
            )
            await self._send_frame(
                writer, b"event: endpoint\r\ndata: /messages/?session_id=fake\r\n\r\n"
            )
            self._streams.append(writer)
            assert self._shutdown is not None
            await self._shutdown.wait()
            return
        payload = __import__("json").loads(body) if body else {}
        self.seen.append(str(payload.get("method", "?")))
        writer.write(b"HTTP/1.1 202 Accepted\r\nContent-Length: 8\r\n\r\nAccepted")
        await writer.drain()
        writer.close()
        if payload.get("method") in ("initialize", "tools/call"):
            import json as _json

            if payload.get("method") == "initialize":
                result: object = {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "serverInfo": {"name": "fake", "version": "0"},
                }
            else:
                result = {"content": [{"type": "text", "text": '[{"a": 1}]'}]}
            frame = _json.dumps(
                {"jsonrpc": "2.0", "id": int(payload.get("id", 0)), "result": result}
            )
            for stream in self._streams:
                await self._send_frame(
                    stream, ("event: message\r\ndata: " + frame + "\r\n\r\n").encode()
                )

    async def _send_frame(self, writer: asyncio.StreamWriter, frame: bytes) -> None:
        writer.write(f"{len(frame):X}\r\n".encode() + frame + b"\r\n")
        await writer.drain()


def test_sse_caller_completes_crlf_handshake() -> None:
    """CRLF frames parse; initialized notification precedes the tool call."""
    from inquest.foundation.mcp import SseMcpCaller

    async def scenario() -> list[str]:
        server = _FakeSseServer()
        await server.start()
        caller = SseMcpCaller(f"http://127.0.0.1:{server.port}")
        try:
            result = await asyncio.wait_for(caller("execute_sql", {"sql": "SELECT 1"}), 15.0)
            assert result.content_text == '[{"a": 1}]'
            assert result.is_error is False
            return list(server.seen)
        finally:
            await caller.close()
            await server.stop()

    seen = asyncio.run(scenario())
    assert seen.index("notifications/initialized") < seen.index("tools/call")
