"""MCP query domain. One port, per-dialect adapters, injectable transports.

Queries reach tenant databases only through MCP servers: Crystal DBA for
Postgres, ORDS or a SQLcl sidecar for Oracle. Transports live in
foundation.mcp; this module owns the query shape, adapters, registry, and
retry policy. Callers are seams so tests script them; live proof runs a real
Crystal server in-process.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from inquest.foundation.logging import get_logger
from inquest.foundation.mcp import (
    McpCaller,
    McpExecutionError,
    McpTransport,
    SseMcpCaller,
    StdioMcpCaller,
    StreamableHttpMcpCaller,
    map_mcp_error,
)
from inquest.foundation.resiliency import AuthFailedError, FailureKind, ResiliencyError
from inquest.foundation.telemetry import timed, traced
from inquest.runtime.config import DiagnosticQueryConfig
from inquest.runtime.db import DatabaseDialect

logger = get_logger(__name__)


class McpServerKind(StrEnum):
    """Closed server vocabulary. One adapter per kind."""

    CRYSTAL = "crystal"
    ORDS = "ords"
    SQLCL = "sqlcl"


class McpUnconfiguredError(ValueError):
    """No MCP server registered for this tenant and datasource."""


class McpServerEntry(BaseModel):
    """One registered server. Secrets ride SecretStr, never logs."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Server identity, unique per registry.")
    kind: McpServerKind = Field(description="Which adapter speaks to it.")
    dialect: DatabaseDialect = Field(description="Tenant database dialect it fronts.")
    transport: McpTransport = Field(description="How to reach it.")
    endpoint: str = Field(min_length=1, description="URL or command, no secrets.")
    args: tuple[str, ...] = Field(
        default=(), description="Stdio argv after the command; values only, never secrets."
    )
    tenant_id: str = Field(min_length=1, description="Owning tenant, or * for shared.")
    datasource_id: str = Field(min_length=1, description="Owning datasource, or * for shared.")
    database: str = Field(default="", description="ORDS pool name; empty when unused.")
    secret: SecretStr | None = Field(
        default=None, description="Bearer/JWT or DSN material, resolved once."
    )


class McpQueryResult(BaseModel):
    """One executed query. Rows are scalar-only; errors are data, not raises."""

    model_config = ConfigDict(frozen=True)

    rows: tuple[dict[str, str | int | float | bool | None], ...] = Field(
        default=(), description="Scalar rows in server order."
    )
    truncated: bool = Field(default=False, description="True when row caps cut.")
    db_error: str = Field(default="", description="Deterministic DB verdict, if any.")


@runtime_checkable
class McpQueryPort(Protocol):
    """Execute read SQL text against one MCP server. Never raises for outcomes."""

    async def execute_text(self, sql: str, timeout_s: float) -> McpQueryResult:
        """Run SQL verbatim. Transport failures raise typed errors; DB verdicts return."""
        ...


def _as_rows(value: object) -> tuple[dict[str, str | int | float | bool | None], ...] | None:
    """Parse structured rows from JSON-ish payloads. None when not row-shaped."""
    if isinstance(value, list):
        rows: list[dict[str, str | int | float | bool | None]] = []
        for entry in value:
            if not isinstance(entry, dict):
                return None
            row: dict[str, str | int | float | bool | None] = {}
            for key, item in entry.items():
                if not isinstance(key, str):
                    return None
                if isinstance(item, str | int | float | bool) or item is None:
                    row[key] = item
                else:
                    row[key] = str(item)
            rows.append(row)
        return tuple(rows)
    if isinstance(value, dict):
        for key in ("rows", "data", "result", "results"):
            nested = value.get(key)
            if nested is not None:
                parsed = _as_rows(nested)
                if parsed is not None:
                    return parsed
        return None
    return None


def rows_from_text(text: str) -> tuple[dict[str, str | int | float | bool | None], ...]:
    """Coerce adapter text into rows.

    JSON arrays win, then Python-literal payloads (Crystal DBA serializes row
    lists with Python repr), otherwise one text blob row. literal_eval only
    parses literals, so untrusted text stays inert either way.
    """
    import ast

    cleaned = text.strip()
    if not cleaned:
        return ()
    parsed: object = None
    try:
        parsed = json.loads(cleaned)
    except (json.JSONDecodeError, ValueError):
        parsed = None
    if parsed is None:
        try:
            parsed = ast.literal_eval(cleaned)
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            parsed = None
    if parsed is not None:
        rows = _as_rows(parsed)
        if rows is not None:
            return rows
    return ({"output": cleaned[:4000]},)


class CrystalAdapter:
    """Postgres via Crystal DBA: execute_sql(sql) over an injected caller."""

    def __init__(self, caller: McpCaller, name: str = "crystal") -> None:
        self._caller = caller
        self._name = name

    @traced("runtime.mcp.execute")
    @timed("runtime.mcp.execute")
    async def execute_text(self, sql: str, timeout_s: float) -> McpQueryResult:
        """Run SQL verbatim through execute_sql. Text errors become typed failures."""
        logger.debug("mcp execute requested server=%s chars=%d", self._name, len(sql))
        try:
            result = await asyncio.wait_for(self._caller("execute_sql", {"sql": sql}), timeout_s)
        except TimeoutError as exc:
            raise ResiliencyError(
                FailureKind.TIMEOUT, f"mcp query timed out: {self._name}"
            ) from exc
        except (ConnectionError, OSError) as exc:
            raise ResiliencyError(
                FailureKind.UNAVAILABLE, f"mcp server unavailable: {self._name}"
            ) from exc
        text = result.content_text
        if result.is_error or text.lower().startswith("error:"):
            raise map_mcp_error(text, self._name)
        return McpQueryResult(rows=rows_from_text(text))


class OrdsAdapter:
    """Oracle via ORDS: sql_run(sql, database) over an injected caller."""

    def __init__(self, caller: McpCaller, database: str, name: str = "ords") -> None:
        self._caller = caller
        self._database = database
        self._name = name

    @traced("runtime.mcp.execute")
    @timed("runtime.mcp.execute")
    async def execute_text(self, sql: str, timeout_s: float) -> McpQueryResult:
        """Run SQL verbatim through sql_run against the configured pool."""
        logger.debug("mcp execute requested server=%s chars=%d", self._name, len(sql))
        try:
            result = await asyncio.wait_for(
                self._caller("sql_run", {"sql": sql, "database": self._database}),
                timeout_s,
            )
        except TimeoutError as exc:
            raise ResiliencyError(
                FailureKind.TIMEOUT, f"mcp query timed out: {self._name}"
            ) from exc
        except (ConnectionError, OSError) as exc:
            raise ResiliencyError(
                FailureKind.UNAVAILABLE, f"mcp server unavailable: {self._name}"
            ) from exc
        text = result.content_text
        if result.is_error or text.lower().startswith("error:"):
            raise map_mcp_error(text, self._name)
        return McpQueryResult(rows=rows_from_text(text))


class SqlclAdapter:
    """Oracle via SQLcl sidecar: connect once, then run-sql per query."""

    def __init__(self, caller: McpCaller, connection: str, name: str = "sqlcl") -> None:
        self._caller = caller
        self._connection = connection
        self._name = name
        self._connected = False
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    def _mutex(self) -> asyncio.Lock:
        """One lock per event loop. Connection state is just a flag."""
        running = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not running:
            self._lock = asyncio.Lock()
            self._lock_loop = running
        return self._lock

    async def _ensure_connected(self, timeout_s: float) -> None:
        async with self._mutex():
            if self._connected:
                return
            result = await asyncio.wait_for(
                self._caller("connect", {"connection": self._connection}), timeout_s
            )
            if result.is_error:
                raise map_mcp_error(result.content_text, self._name)
            self._connected = True

    @traced("runtime.mcp.execute")
    @timed("runtime.mcp.execute")
    async def execute_text(self, sql: str, timeout_s: float) -> McpQueryResult:
        """Connect once per process, then run-sql verbatim."""
        logger.debug("mcp execute requested server=%s chars=%d", self._name, len(sql))
        await self._ensure_connected(timeout_s)
        try:
            result = await asyncio.wait_for(self._caller("run-sql", {"sql": sql}), timeout_s)
        except TimeoutError as exc:
            raise ResiliencyError(
                FailureKind.TIMEOUT, f"mcp query timed out: {self._name}"
            ) from exc
        except (ConnectionError, OSError) as exc:
            raise ResiliencyError(
                FailureKind.UNAVAILABLE, f"mcp server unavailable: {self._name}"
            ) from exc
        text = result.content_text
        if result.is_error or text.lower().startswith("error:"):
            raise map_mcp_error(text, self._name)
        return McpQueryResult(rows=rows_from_text(text))


class McpServerRegistry:
    """Route (tenant, datasource, dialect) to a registered server. Read-only inventory."""

    def __init__(self, servers: Sequence[McpServerEntry]) -> None:
        self._servers = list(servers)

    @traced("runtime.mcp.resolve")
    @timed("runtime.mcp.resolve")
    def resolve(
        self, tenant_id: str, datasource_id: str, dialect: DatabaseDialect
    ) -> McpServerEntry:
        """First exact (tenant, datasource, dialect) wins, then datasource-wide."""
        logger.debug(
            "mcp resolve requested tenant_id=%s datasource_id=%s dialect=%s",
            tenant_id,
            datasource_id,
            dialect.value,
        )
        for server in self._servers:
            if (
                server.tenant_id == tenant_id
                and server.datasource_id == datasource_id
                and server.dialect is dialect
            ):
                return server
        for server in self._servers:
            if (
                server.tenant_id in (tenant_id, "*")
                and server.datasource_id in (datasource_id, "*")
                and server.dialect is dialect
            ):
                return server
        raise McpUnconfiguredError(
            f"no MCP server for tenant {tenant_id} datasource {datasource_id}"
        )


def _retry_delay(attempt: int, config: DiagnosticQueryConfig) -> float:
    import random

    grown = config.base_delay_s * (2.0 ** max(0, attempt - 1))
    return grown + random.uniform(0.0, config.jitter_s)


def retry_after_s(exc: BaseException, cap: float) -> float | None:
    """First-party delay hint capped by policy. None when absent or invalid."""
    raw = getattr(exc, "retry_after_s", None)
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    if raw < 0:
        return None
    return min(float(raw), cap)


@traced("runtime.mcp.execute_retry")
@timed("runtime.mcp.execute_retry")
async def execute_with_retry(
    port: McpQueryPort,
    sql: str,
    config: DiagnosticQueryConfig,
    server: str,
) -> McpQueryResult:
    """Execute with bounded retries on retryable kinds. Raises when exhausted.

    Retryable: timeout, rate-limited, unavailable. Auth, deterministic DB
    verdicts, and invalid shapes fail immediately — retrying them is wrong.
    """
    logger.debug(
        "mcp retry requested server=%s chars=%d max_attempts=%d",
        server,
        len(sql),
        config.max_attempts,
    )
    attempt = 0
    while True:
        attempt += 1
        try:
            result = await asyncio.wait_for(
                port.execute_text(sql, config.timeout_s), config.timeout_s
            )
        except AuthFailedError:
            logger.warning(
                "mcp attempt refused server=%s attempt=%d", server, attempt, exc_info=True
            )
            raise
        except McpExecutionError:
            logger.warning(
                "mcp attempt failed server=%s attempt=%d", server, attempt, exc_info=True
            )
            raise
        except ResiliencyError as exc:
            if exc.kind not in (
                FailureKind.TIMEOUT,
                FailureKind.RATE_LIMITED,
                FailureKind.UNAVAILABLE,
            ):
                raise
            if attempt >= config.max_attempts:
                logger.warning(
                    "mcp attempts exhausted server=%s attempts=%d kind=%s",
                    server,
                    attempt,
                    exc.kind.value,
                    exc_info=True,
                )
                raise
            hinted = retry_after_s(exc, config.retry_after_cap_s)
            delay = hinted if hinted is not None else _retry_delay(attempt, config)
            logger.warning(
                "mcp retry scheduled server=%s attempt=%d kind=%s delay_s=%.2f",
                server,
                attempt,
                exc.kind.value,
                delay,
                exc_info=True,
            )
            await asyncio.sleep(delay)
            continue
        return result


def build_crystal_adapter(caller: McpCaller, name: str = "crystal") -> CrystalAdapter:
    """Build the Postgres adapter over an injected caller."""
    logger.info("crystal adapter built server=%s", name)
    return CrystalAdapter(caller, name)


def build_ords_adapter(caller: McpCaller, database: str, name: str = "ords") -> OrdsAdapter:
    """Build the ORDS adapter over an injected caller."""
    logger.info("ords adapter built server=%s database=%s", name, database)
    return OrdsAdapter(caller, database, name)


def build_sqlcl_adapter(caller: McpCaller, connection: str, name: str = "sqlcl") -> SqlclAdapter:
    """Build the SQLcl sidecar adapter over an injected caller."""
    logger.info("sqlcl adapter built server=%s", name)
    return SqlclAdapter(caller, connection, name)


def build_stdio_caller(command: str, args: Sequence[str]) -> StdioMcpCaller:
    """Build a stdio caller. Secrets ride process env, resolved once by the caller."""
    return StdioMcpCaller(command, args)


def _stdio_env(entry: McpServerEntry) -> dict[str, str] | None:
    """Process env for a stdio spawn. Crystal carries its DSN; SQLcl needs none."""
    if entry.kind is McpServerKind.CRYSTAL:
        if entry.secret is None:
            return None
        return {"DATABASE_URI": entry.secret.get_secret_value()}
    return None


def _http_headers(entry: McpServerEntry) -> dict[str, str]:
    """Auth headers for network transports. ORDS uses bearer JWT; others none."""
    if entry.kind is McpServerKind.ORDS and entry.secret is not None:
        return {"Authorization": f"Bearer {entry.secret.get_secret_value()}"}
    return {}


def build_caller_for_server(entry: McpServerEntry, timeout_s: float | None = None) -> McpCaller:
    """Bind one registry entry to its transport caller. Secrets resolved once here."""
    if entry.transport is McpTransport.STDIO:
        return StdioMcpCaller(entry.endpoint, entry.args, _stdio_env(entry))
    headers = _http_headers(entry)
    if entry.transport is McpTransport.SSE:
        return SseMcpCaller(entry.endpoint, headers, timeout_s)
    return StreamableHttpMcpCaller(entry.endpoint, headers, timeout_s)


def close_stdio_caller(caller: StdioMcpCaller) -> None:
    """Terminate a stdio caller from sync contexts. Teardown only."""
    asyncio.run(caller.close())


__all__ = [
    "CrystalAdapter",
    "McpExecutionError",
    "McpQueryPort",
    "McpQueryResult",
    "McpServerEntry",
    "McpServerKind",
    "McpServerRegistry",
    "McpUnconfiguredError",
    "OrdsAdapter",
    "SqlclAdapter",
    "build_caller_for_server",
    "build_crystal_adapter",
    "build_ords_adapter",
    "build_sqlcl_adapter",
    "build_stdio_caller",
    "close_stdio_caller",
    "execute_with_retry",
    "retry_after_s",
    "rows_from_text",
]
