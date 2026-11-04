"""MCP query port fakes for consumer tests. Scripted outcomes, no I/O."""

from __future__ import annotations

from collections.abc import Callable

from inquest.foundation.mcp import McpExecutionError
from inquest.foundation.resiliency import FailureKind, ResiliencyError
from inquest.runtime.mcp import McpQueryPort, McpQueryResult


class ScriptedMcpQuery:
    """McpQueryPort fake returning canned rows or raising scripted failures."""

    def __init__(
        self,
        *rows: dict[str, str | int | float | bool | None],
        failure: BaseException | None = None,
    ) -> None:
        self._rows = rows
        self._failure = failure
        self.executed: list[str] = []

    async def execute_text(self, sql: str, timeout_s: float) -> McpQueryResult:
        """Return canned rows or raise the scripted failure. Records the SQL."""
        _ = timeout_s
        self.executed.append(sql)
        if self._failure is not None:
            raise self._failure
        return McpQueryResult(rows=tuple(self._rows))


def FailingMcpQuery(kind: FailureKind = FailureKind.UNAVAILABLE) -> ScriptedMcpQuery:  # noqa: N802
    """Scripted port that always raises the typed failure."""
    return ScriptedMcpQuery(failure=ResiliencyError(kind, "scripted down"))


def DbErrorMcpQuery(detail: str) -> ScriptedMcpQuery:  # noqa: N802
    """Scripted port that always returns a deterministic DB verdict."""
    port = ScriptedMcpQuery()
    port._failure = McpExecutionError(detail)
    return port


def assert_mcp_port_contract(make: Callable[[], McpQueryPort]) -> None:
    """Shared McpQueryPort shape: verbatim SQL in, rows or typed failure out."""
    import asyncio

    async def _check() -> None:
        port = make()
        assert isinstance(port, McpQueryPort)
        ok = await port.execute_text("SELECT 1", 5.0)
        assert isinstance(ok, McpQueryResult)
        assert isinstance(ok.rows, tuple)

    asyncio.run(_check())


__all__ = ["DbErrorMcpQuery", "FailingMcpQuery", "ScriptedMcpQuery", "assert_mcp_port_contract"]
