"""Transport callers. One persistent channel per caller; never shared.

Moved verbatim from the runtime query seam: behavior identical, home changed.
Timeouts are client-scoped (connection and client deadlines); call-scoped
waits stay with the callers that need them.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager

import httpx

from inquest.foundation.mcp.core.model import McpToolResult
from inquest.foundation.resiliency import AuthFailedError, FailureKind, ResiliencyError

McpCaller = Callable[[str, Mapping[str, object]], Awaitable[McpToolResult]]
"""Transport seam: tool name plus args in, text result out. Scripted in tests."""


class McpExecutionError(ValueError):
    """Deterministic MCP verdict. Fails fast, never retried."""


_RETRYABLE_MARKS = (
    "timed out",
    "timeout",
    "connection",
    "unavailable",
    "refused",
    "reset",
    "broken pipe",
    "eof",
    "temporarily",
    "throttle",
    "rate limit",
    "429",
    "503",
    "504",
)
_AUTH_MARKS = (
    "password",
    "authentication",
    "role ",
    "permission denied",
    "unauthorized",
    "401",
    "403",
    "jwt",
    "token",
)


def map_mcp_error(text: str, server: str) -> BaseException:
    """Map failure text onto the typed taxonomy. Details ride along."""
    lowered = text.lower()
    if any(mark in lowered for mark in _AUTH_MARKS):
        return AuthFailedError(f"mcp server refused credentials: {server}: {text[:300]}")
    if "rate limit" in lowered or "429" in lowered:
        return ResiliencyError(FailureKind.RATE_LIMITED, f"mcp throttled: {server}")
    if any(mark in lowered for mark in _RETRYABLE_MARKS):
        if "timed out" in lowered or "timeout" in lowered:
            return ResiliencyError(FailureKind.TIMEOUT, f"mcp query timed out: {server}")
        return ResiliencyError(FailureKind.UNAVAILABLE, f"mcp server unavailable: {server}")
    return McpExecutionError(f"{text[:2000]}")


def _rpc_request(request_id: int, method: str, params: Mapping[str, object] | None = None) -> str:
    envelope: dict[str, object] = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": method,
    }
    if params is not None:
        envelope["params"] = dict(params)
    return json.dumps(envelope)


def _rpc_result(payload: Mapping[str, object], request_id: int) -> Mapping[str, object]:
    if payload.get("jsonrpc") != "2.0" or payload.get("id") != request_id:
        raise McpExecutionError("malformed MCP response envelope")
    if "error" in payload:
        raise McpExecutionError(f"mcp error: {payload['error']}")
    result = payload.get("result")
    if not isinstance(result, Mapping):
        raise McpExecutionError("malformed MCP result envelope")
    return result


def _content_text(result: Mapping[str, object]) -> McpToolResult:
    parts = result.get("content")
    texts: list[str] = []
    is_error = bool(result.get("isError", False))
    if isinstance(parts, list):
        for part in parts:
            if isinstance(part, Mapping) and part.get("type") == "text":
                text = part.get("text")
                if isinstance(text, str):
                    texts.append(text)
    elif isinstance(parts, str):
        texts.append(parts)
    structured = result.get("structuredContent")
    if not texts and structured is not None:
        texts.append(json.dumps(structured))
    return McpToolResult(content_text="\n".join(texts), is_error=is_error)


class StdioMcpCaller:
    """JSON-RPC over a subprocess stdio pair. One persistent process per caller."""

    def __init__(
        self, command: str, args: Sequence[str], env: Mapping[str, str] | None = None
    ) -> None:
        self._command = command
        self._args = list(args)
        self._env = dict(env) if env is not None else None
        self._process: asyncio.subprocess.Process | None = None
        self._process_loop: asyncio.AbstractEventLoop | None = None
        self._request_id = 0
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    def _mutex(self) -> asyncio.Lock:
        """One lock per event loop. Subprocesses never migrate loops."""
        running = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not running:
            self._lock = asyncio.Lock()
            self._lock_loop = running
        return self._lock

    async def _ensure_started(self) -> None:
        running = asyncio.get_running_loop()
        if (
            self._process is not None
            and self._process.returncode is None
            and self._process_loop is running
        ):
            return
        self._process = None
        self._process_loop = running
        import os

        environment = dict(os.environ)
        if self._env is not None:
            environment.update(self._env)
        self._process = await asyncio.create_subprocess_exec(
            self._command,
            *self._args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment,
        )
        await self._initialize()

    async def _exchange(self, payload: str) -> Mapping[str, object]:
        assert self._process is not None
        assert self._process.stdin is not None
        assert self._process.stdout is not None
        self._process.stdin.write((payload + "\n").encode("utf-8"))
        await self._process.stdin.drain()
        line = await self._process.stdout.readline()
        if not line:
            raise McpExecutionError("mcp stdio server closed the stream")
        decoded: object = json.loads(line.decode("utf-8"))
        if not isinstance(decoded, Mapping):
            raise McpExecutionError("malformed MCP stdio frame")
        return decoded

    async def _initialize(self) -> None:
        self._request_id += 1
        request_id = self._request_id
        await self._exchange(
            _rpc_request(
                request_id,
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "inquest", "version": "0.1.0"},
                },
            )
        )
        assert self._process is not None and self._process.stdin is not None
        notification = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._process.stdin.write((notification + "\n").encode("utf-8"))
        await self._process.stdin.drain()

    async def __call__(self, tool: str, args: Mapping[str, object]) -> McpToolResult:
        """Call one tool. Process lifecycle is owned here; never shared across callers."""
        async with self._mutex():
            await self._ensure_started()
            self._request_id += 1
            request_id = self._request_id
            payload = await self._exchange(
                _rpc_request(request_id, "tools/call", {"name": tool, "arguments": dict(args)})
            )
            return _content_text(_rpc_result(payload, request_id))

    async def close(self) -> None:
        """Terminate the server process. Teardown only; never raises."""
        process, self._process = self._process, None
        self._process_loop = None
        if process is None:
            return
        try:
            if process.returncode is None:
                process.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(process.wait(), 5.0)
        except (TimeoutError, RuntimeError):
            try:
                process.kill()
            except ProcessLookupError:
                pass


class StreamableHttpMcpCaller:
    """Streamable HTTP transport over httpx. Session id tracked per caller."""

    def __init__(
        self,
        url: str,
        headers: Mapping[str, str] | None = None,
        timeout_s: float | None = None,
    ) -> None:
        self._url = url
        self._headers = dict(headers) if headers is not None else {}
        self._timeout_s = timeout_s if timeout_s is not None else 60.0
        self._session_id = ""
        self._request_id = 0
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        self._initialized = False

    def _mutex(self) -> asyncio.Lock:
        """One lock per event loop. Sessions are just headers and survive moves."""
        running = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not running:
            self._lock = asyncio.Lock()
            self._lock_loop = running
        return self._lock

    def _base_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
            **self._headers,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    @staticmethod
    def _parse_response_body(text: str, content_type: str) -> Mapping[str, object]:
        """Accept a bare JSON-RPC response or an SSE stream carrying one."""
        cleaned = text.strip()
        if not cleaned:
            raise McpExecutionError("empty MCP HTTP response")
        if "text/event-stream" in content_type or cleaned.startswith("event:"):
            for line in cleaned.splitlines():
                if line.startswith("data:"):
                    decoded: object = json.loads(line[len("data:") :].strip())
                    if isinstance(decoded, Mapping):
                        return decoded
            raise McpExecutionError("no data frame in MCP SSE response")
        decoded_root: object = json.loads(cleaned)
        if not isinstance(decoded_root, Mapping):
            raise McpExecutionError("malformed MCP HTTP response")
        return decoded_root

    async def _post(self, payload: str) -> Mapping[str, object]:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            response = await client.post(
                self._url, content=payload.encode("utf-8"), headers=self._base_headers()
            )
            response.raise_for_status()
            session = response.headers.get("Mcp-Session-Id", "")
            if session:
                self._session_id = session
            return self._parse_response_body(
                response.text, response.headers.get("content-type", "")
            )

    async def _initialize(self) -> None:
        self._request_id += 1
        await self._post(
            _rpc_request(
                self._request_id,
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "inquest", "version": "0.1.0"},
                },
            )
        )
        self._initialized = True

    async def __call__(self, tool: str, args: Mapping[str, object]) -> McpToolResult:
        """Call one tool. Session handshake happens once, lazily."""
        async with self._mutex():
            if not self._initialized:
                await self._initialize()
            self._request_id += 1
            request_id = self._request_id
            payload = await self._post(
                _rpc_request(request_id, "tools/call", {"name": tool, "arguments": dict(args)})
            )
            return _content_text(_rpc_result(payload, request_id))


class SseMcpCaller:
    """Legacy SSE transport: one held-open GET stream plus POSTs to the endpoint.

    Responses arrive on the GET stream keyed by request id; a background task
    pumps frames into a pending map. Used for operator-owned SSE servers.
    """

    def __init__(
        self,
        url: str,
        headers: Mapping[str, str] | None = None,
        timeout_s: float | None = None,
    ) -> None:
        self._url = url.rstrip("/")
        self._headers = dict(headers) if headers is not None else {}
        self._timeout_s = timeout_s if timeout_s is not None else 60.0
        self._request_id = 0
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending: dict[int, asyncio.Future[Mapping[str, object]]] = {}
        self._pump: asyncio.Task[None] | None = None
        self._endpoint = ""
        self._client: httpx.AsyncClient | None = None
        self._stream_cm: AbstractAsyncContextManager[httpx.Response] | None = None
        self._did_init = False

    def _mutex(self) -> asyncio.Lock:
        """One lock per event loop. Pump and futures never migrate loops."""
        running = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not running:
            self._lock = asyncio.Lock()
            self._lock_loop = running
        if self._loop is not running:
            self._reset_for_loop(running)
        return self._lock

    def _reset_for_loop(self, running: asyncio.AbstractEventLoop) -> None:
        if self._pump is not None and not self._pump.done():
            self._pump.cancel()
        self._pump = None
        self._stream_cm = None
        self._pending = {}
        self._endpoint = ""
        self._did_init = False
        self._loop = running

    async def _ensure_connected(self) -> None:
        if self._pump is not None and not self._pump.done() and self._endpoint:
            return
        await self._close_stream()
        if self._client is not None:
            try:
                await self._client.aclose()
            except RuntimeError:
                pass
            self._client = None
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(self._timeout_s))
        self._endpoint = ""
        # Hold the GET stream open for the caller's life: closing it would
        # orphan the session the server binds to this connection.
        stream = self._client.stream("GET", f"{self._url}/sse", headers=self._headers)
        response = await stream.__aenter__()
        response.raise_for_status()
        self._stream_cm = stream
        self._pump = asyncio.create_task(self._drain(response))

    async def _close_stream(self) -> None:
        pump, self._pump = self._pump, None
        if pump is not None and not pump.done():
            pump.cancel()
            # Await the cancelled pump before touching the response it reads:
            # closing the stream under an in-flight read wedges __aexit__.
            # Bounded so a pump that ignores cancellation cannot wedge close.
            try:
                async with asyncio.timeout(5.0):
                    await pump
            except (asyncio.CancelledError, TimeoutError):
                pass
        stream, self._stream_cm = self._stream_cm, None
        if stream is not None:
            try:
                await stream.__aexit__(None, None, None)
            except RuntimeError:
                pass

    async def _drain(self, response: httpx.Response) -> None:
        buffer = ""
        async for chunk in response.aiter_text():
            buffer += chunk.replace("\r\n", "\n")
            while "\n\n" in buffer:
                frame, buffer = buffer.split("\n\n", 1)
                event = ""
                data = ""
                for line in frame.splitlines():
                    if line.startswith("event:"):
                        event = line[len("event:") :].strip()
                    elif line.startswith("data:"):
                        data += line[len("data:") :].strip()
                if event == "endpoint":
                    self._endpoint = data
                    continue
                if not data:
                    continue
                try:
                    payload: object = json.loads(data)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(payload, Mapping):
                    continue
                request_id = payload.get("id")
                if isinstance(request_id, int) and request_id in self._pending:
                    future = self._pending.pop(request_id)
                    if not future.done():
                        future.set_result(payload)

    async def _await_endpoint(self, timeout_s: float = 30.0) -> str:
        deadline = asyncio.get_running_loop().time() + timeout_s
        while not self._endpoint:
            if asyncio.get_running_loop().time() > deadline:
                raise McpExecutionError("mcp SSE endpoint never announced")
            await asyncio.sleep(0.1)
        return self._endpoint

    def _post_url(self, endpoint: str) -> str:
        if endpoint.startswith("http"):
            return endpoint
        return f"{self._url}{endpoint}"

    async def _initialize(self) -> None:
        endpoint = await self._await_endpoint()
        assert self._client is not None
        self._request_id += 1
        request_id = self._request_id
        future: asyncio.Future[Mapping[str, object]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        await self._client.post(
            self._post_url(endpoint),
            content=_rpc_request(
                request_id,
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "inquest", "version": "0.1.0"},
                },
            ),
            headers={"Content-Type": "application/json"},
        )
        await asyncio.wait_for(asyncio.shield(future), 30.0)
        # Complete the handshake: servers reject requests until they see this.
        await self._client.post(
            self._post_url(endpoint),
            content=json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            headers={"Content-Type": "application/json"},
        )

    async def __call__(self, tool: str, args: Mapping[str, object]) -> McpToolResult:
        """Call one tool. Connects lazily; the GET stream stays open for life."""
        async with self._mutex():
            await self._ensure_connected()
            await self._initialize_once()
            assert self._client is not None
            endpoint = await self._await_endpoint()
            self._request_id += 1
            request_id = self._request_id
            future: asyncio.Future[Mapping[str, object]] = (
                asyncio.get_running_loop().create_future()
            )
            self._pending[request_id] = future
            await self._client.post(
                self._post_url(endpoint),
                content=_rpc_request(
                    request_id, "tools/call", {"name": tool, "arguments": dict(args)}
                ),
                headers={"Content-Type": "application/json"},
            )
            payload = await asyncio.wait_for(asyncio.shield(future), 120.0)
            return _content_text(_rpc_result(payload, request_id))

    async def _initialize_once(self) -> None:
        if self._did_init:
            return
        await self._initialize()
        self._did_init = True

    async def close(self) -> None:
        """Stop the pump, release the stream, close the client. Never raises."""
        await self._close_stream()
        client, self._client = self._client, None
        self._pending = {}
        self._endpoint = ""
        self._did_init = False
        if client is not None:
            try:
                await client.aclose()
            except RuntimeError:
                pass


__all__ = [
    "McpCaller",
    "McpExecutionError",
    "SseMcpCaller",
    "StdioMcpCaller",
    "StreamableHttpMcpCaller",
    "map_mcp_error",
]
