"""Database catalog capture. Live catalog reflection into TableSchema rows.

Phase 1 of datastore truth: connect (Postgres async, Oracle sync-on-bridge),
reflect tables/columns/keys/foreign keys, and return them as the same
``TableSchema`` shapes C05 builds from static DDL — so linking, hub ranking,
and traversal work unchanged against live database truth.

Snapshots persist in the investigations DB keyed by (tenant, datasource) with
a content fingerprint; rescans rebuild only on fingerprint mismatch. Grant
checks run per table through the injected ``GrantPort`` before any row is
returned — a refusal fails the whole capture closed.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable
from urllib.parse import parse_qsl, unquote, urlparse

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.exc import NoSuchTableError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from inquest.code_intel.model import ColumnSchema, ForeignKeyRef, TableRef, TableSchema
from inquest.foundation.http.core.blocking import run_blocking
from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.resiliency import (
    AuthFailedError,
    FailureKind,
    ResiliencyError,
)
from inquest.foundation.secrets.core.refs import SecretRef
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.grants import GrantPort
from inquest.profiles.model import ProfilePort
from inquest.runtime.config import RuntimeConfig

logger = get_logger(__name__)

_ORACLE_SYSTEM_OWNERS = frozenset(
    {
        "AUDSYS",
        "SYS",
        "SYSTEM",
        "OUTLN",
        "DIP",
        "DBSNMP",
        "APPQOSSYS",
        "WMSYS",
        "XDB",
        "ANONYMOUS",
        "CTXSYS",
        "EXFSYS",
        "MDSYS",
        "OLAPSYS",
        "ORDSYS",
        "SI_INFORMTN_SCHEMA",
    }
)

_PG_SYSTEM_SCHEMAS = frozenset({"pg_catalog", "information_schema"})

_AUTH_SQLSTATES = ("28",)
_AUTH_ORACLE_CODES = frozenset({1017, 1005})
_MISSING_CATALOG_SQLSTATES = frozenset({"3D000"})

_FALSE_STRINGS = frozenset({"0", "false", "no", "off"})
"""Closed falsy vocabulary for boolean DSN query flags. Anything else is true."""


def oracle_tcps_connect_args(dsn: str) -> dict[str, object] | None:
    """TCPS connect args for an Oracle DSN, or None for plain TCP.

    The SQLAlchemy oracle dialect builds a DESCRIPTION with PROTOCOL=TCP and
    ignores ?protocol=tcps beside it, so a TCPS listener resets the
    handshake. When the DSN query carries protocol=tcps, translate it into a
    real Easy Connect Plus TCPS descriptor plus driver kwargs: ssl_server_dn
    follows ssl_server_dn_match (default on; explicit falsy strings opt out
    for grid names whose certs never match the resolved address).
    Pure string work; never connects, never logs the password.
    """
    parts = urlparse(dsn)
    query = dict(parse_qsl(parts.query))
    if query.get("protocol", "tcp").lower() != "tcps":
        return None
    host = parts.hostname or ""
    port = parts.port or 1521
    service = parts.path.lstrip("/") or query.get("service_name", "")
    descriptor = f"tcps://{host}:{port}/{service}"
    args: dict[str, object] = {
        "dsn": descriptor,
        "user": unquote(parts.username or ""),
        "password": unquote(parts.password or ""),
    }
    if "ssl_server_dn_match" in query:
        args["ssl_server_dn_match"] = query["ssl_server_dn_match"].lower() not in _FALSE_STRINGS
    return args


def dsn_connection_metadata(dsn: str) -> tuple[str, str, str, bool] | None:
    """Non-secret connection metadata from a stored DSN: host, port, database, tcps.

    Returns None when the DSN has no usable host or database. Userinfo is
    never read here; callers must not log or return it from this helper's
    output, which carries none of it by construction.
    """
    parts = urlparse(dsn)
    query = dict(parse_qsl(parts.query))
    host = parts.hostname or ""
    scheme = (parts.scheme or "").lower()
    if scheme.startswith("oracle"):
        default_port = 1521
    elif scheme.startswith("postgres"):
        default_port = 5432
    else:
        return None
    port = str(parts.port or default_port)
    database = parts.path.lstrip("/") or query.get("service_name", "")
    tcps = query.get("protocol", "tcp").lower() == "tcps"
    if not host or not database:
        return None
    return host, port, database, tcps


def create_oracle_engine(dsn: str, **kwargs: object) -> Engine:
    """Create an Oracle sync engine, honoring ?protocol=tcps when present.

    Plain DSNs pass through to create_engine untouched. TCPS DSNs are
    rebuilt as oracle+oracledb:// with the descriptor and credentials as
    connect args, since the dialect cannot express TCPS from the URL alone.
    """
    tcps = oracle_tcps_connect_args(dsn)
    if tcps is None:
        return create_engine(dsn, **kwargs)
    existing = kwargs.get("connect_args")
    connect_args: dict[str, object] = dict(existing) if isinstance(existing, dict) else {}
    connect_args.update(tcps)
    kwargs["connect_args"] = connect_args
    return create_engine("oracle+oracledb://", **kwargs)


class DatabaseDialect(StrEnum):
    """Supported tenant database dialects. Closed vocabulary."""

    POSTGRESQL = "postgresql"
    ORACLE = "oracle"


class DatasourceRef(BaseModel):
    """Where and how to connect. Secret material rides SecretStr, never logs."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, description="Datasource identity, matches grants.")
    dialect: DatabaseDialect = Field(description="Which adapter reflects the catalog.")
    namespace: str | None = Field(
        default=None, description="Schema/owner filter. None scans all visible."
    )
    dsn: SecretStr = Field(description="Full SQLAlchemy URL for the dialect.")


class ReflectedColumn(BaseModel):
    """One live column. Boundary shape; plain data for fixture-driven tests."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Column name as the database reports it.")
    data_type: str = Field(min_length=1, description="Rendered column type, e.g. VARCHAR(50).")
    nullable: bool = Field(default=True, description="Nullability as reported.")


class ReflectedTable(BaseModel):
    """One live table. Boundary shape; plain data for fixture-driven tests."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Table name as the database reports it.")
    columns: tuple[ReflectedColumn, ...] = Field(
        default=(), description="Columns in ordinal order."
    )
    primary_key: tuple[str, ...] = Field(default=(), description="Key columns.")
    foreign_keys: tuple[ForeignKeyRef, ...] = Field(
        default=(), description="Outbound edges, reused C05 shape."
    )


class DatabaseCatalogRequest(BaseModel):
    """Capture or refresh one datasource catalog. Owned by the catalog port."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    source: DatasourceRef = Field(description="Where and how to connect.")
    table_allowlist: tuple[str, ...] | None = Field(
        default=None, description="Restrict capture to these tables. None scans all visible."
    )
    max_tables: int = Field(default=500, ge=1, description="Ceiling on returned tables.")
    max_age_s: float | None = Field(
        default=None, description="Reuse a snapshot newer than this. None always rescans."
    )
    force_refresh: bool = Field(default=False, description="Ignore any stored snapshot.")


class DatabaseCatalogResult(BaseModel):
    """One catalog snapshot page. Empty tables are valid; absence is not failure."""

    model_config = ConfigDict(frozen=True)

    tables: tuple[TableSchema, ...] = Field(default=(), description="Captured catalog.")
    dialect: DatabaseDialect = Field(description="Dialect the catalog was read with.")
    reflected_at: datetime = Field(description="When the snapshot was built.")
    from_snapshot: bool = Field(default=False, description="True when served from storage.")
    truncated: bool = Field(default=False, description="True when ceilings cut the page.")
    limitation_code: str = Field(
        default="", description="Closed vocab: '' ok, 'truncated' when ceilings cut."
    )


class StoredCatalog(BaseModel):
    """Persisted catalog row. Storage seam shape, never a request envelope."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    datasource_id: str = Field(min_length=1)
    dialect: DatabaseDialect
    fingerprint: str = Field(min_length=1, description="Canonical catalog sha256.")
    tables: tuple[TableSchema, ...] = Field(default=())
    reflected_at: datetime
    checked_at: datetime


class DatasourceError(ValueError):
    """Invalid datasource shape or catalog. Fails closed, never retried."""


class DatasourceRefusedError(ValueError):
    """Grant refusal during capture. Names the table that stopped the capture."""

    def __init__(self, table: str, reason: str) -> None:
        super().__init__(f"datasource refused table: {table} ({reason})")
        self.table = table
        self.reason = reason


@runtime_checkable
class CatalogSnapshotPort(Protocol):
    """Snapshot storage seam. One current row per (tenant, datasource).

    Sync methods serve sync callers; async twins serve async callers on
    their own loop. Async callers must never bridge through the sync
    methods: pooled connections are loop-bound, and a bridge hop onto a
    foreign loop fails closed at the driver.
    """

    def get(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Return the stored snapshot, or None when absent."""
        ...

    def put(self, snapshot: StoredCatalog) -> StoredCatalog:
        """Upsert one snapshot. Returns it as stored."""
        ...

    def touch(self, tenant_id: str, datasource_id: str, at: datetime) -> None:
        """Mark a rescan that left the snapshot unchanged."""
        ...

    async def aget(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Async twin of get, for callers already on a loop."""
        ...

    async def aput(self, snapshot: StoredCatalog) -> StoredCatalog:
        """Async twin of put, for callers already on a loop."""
        ...

    async def atouch(self, tenant_id: str, datasource_id: str, at: datetime) -> None:
        """Async twin of touch, for callers already on a loop."""
        ...


@runtime_checkable
class DatabaseCatalogPort(Protocol):
    """Capture a datasource catalog. Live truth, grant-gated per table."""

    async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
        """Return the catalog: stored snapshot when fresh, else reflect and store."""
        ...


def fingerprint_tables(tables: Sequence[ReflectedTable]) -> str:
    """Canonical catalog hash. Order-insensitive; structure only, never row counts."""
    canonical = sorted(
        (
            table.name,
            tuple(sorted((c.name, c.data_type, c.nullable) for c in table.columns)),
            tuple(sorted(table.primary_key)),
            tuple(
                sorted(
                    (fk.ref_table, tuple(fk.columns), tuple(fk.ref_columns))
                    for fk in table.foreign_keys
                )
            ),
        )
        for table in tables
    )
    return hashlib.sha256(json.dumps(canonical, sort_keys=True).encode("utf-8")).hexdigest()


def reflect_to_tables(
    tables: Sequence[ReflectedTable], datasource_id: str
) -> tuple[TableSchema, ...]:
    """Project reflected tables onto the shared TableSchema shape."""
    return tuple(
        TableSchema(
            table_ref=TableRef(datasource_id=datasource_id, table_name=table.name),
            columns=tuple(
                ColumnSchema(name=column.name, data_type=column.data_type, nullable=column.nullable)
                for column in table.columns
            ),
            primary_key=tuple(table.primary_key),
            foreign_keys=tuple(table.foreign_keys),
        )
        for table in tables
    )


def _oracle_code(exc: BaseException) -> int | None:
    code = getattr(exc, "code", None)
    return code if isinstance(code, int) else None


def _sqlstate(exc: BaseException) -> str | None:
    state = getattr(exc, "sqlstate", None)
    return state if isinstance(state, str) else None


def map_db_error(exc: BaseException, datasource_id: str) -> BaseException:
    """Map provider failures onto the typed taxonomy. Missing catalogs stay empty-safe."""
    if isinstance(exc, ResiliencyError | DatasourceError | DatasourceRefusedError):
        return exc
    if isinstance(exc, TimeoutError):
        return ResiliencyError(FailureKind.TIMEOUT, f"datasource timed out: {datasource_id}")
    state = _sqlstate(exc)
    if state is not None and state.startswith(_AUTH_SQLSTATES):
        return AuthFailedError(f"datasource refused credentials: {datasource_id}")
    if state is not None and state in _MISSING_CATALOG_SQLSTATES:
        return DatasourceError(f"datasource catalog missing: {datasource_id}")
    code = _oracle_code(exc)
    if code is not None and code in _AUTH_ORACLE_CODES:
        return AuthFailedError(f"datasource refused credentials: {datasource_id}")
    if isinstance(exc, PermissionError):
        return AuthFailedError(f"datasource refused credentials: {datasource_id}")
    if isinstance(exc, ConnectionError):
        return ResiliencyError(FailureKind.UNAVAILABLE, f"datasource unavailable: {datasource_id}")
    name = type(exc).__module__
    if "oracledb" in name or "asyncpg" in name:
        return ResiliencyError(FailureKind.UNAVAILABLE, f"datasource unavailable: {datasource_id}")
    if code is not None:
        return ResiliencyError(FailureKind.UNAVAILABLE, f"datasource unavailable: {datasource_id}")
    return exc


def _inspector(sync_conn: Connection) -> Inspector:
    """Inspector or fail-closed. SQLAlchemy types it optional; absence is a bug."""
    inspector = inspect(sync_conn)
    assert inspector is not None
    return inspector


def _collect_postgres(
    sync_conn: Connection,
    source: DatasourceRef,
    table_allowlist: tuple[str, ...] | None = None,
) -> list[ReflectedTable]:
    """Reflect visible Postgres tables. Allowlisted tables only when scoped.

    The schema listing still runs per schema (one cheap query), but column,
    key, and foreign-key inspection is skipped for non-listed tables.
    """
    inspector = _inspector(sync_conn)
    schemas = (
        [source.namespace]
        if source.namespace is not None
        else sorted(s for s in inspector.get_schema_names() if s not in _PG_SYSTEM_SCHEMAS)
    )
    wanted = set(table_allowlist) if table_allowlist is not None else None
    tables: list[ReflectedTable] = []
    for schema in schemas:
        names = sorted(inspector.get_table_names(schema=schema))
        if wanted is not None:
            names = [name for name in names if name in wanted]
        for name in names:
            columns = tuple(
                ReflectedColumn(
                    name=str(column["name"]),
                    data_type=str(column["type"]),
                    nullable=bool(column.get("nullable", True)),
                )
                for column in inspector.get_columns(name, schema=schema)
            )
            pk = tuple(
                inspector.get_pk_constraint(name, schema=schema).get("constrained_columns", ())
            )
            fks = tuple(
                ForeignKeyRef(
                    columns=tuple(fk.get("constrained_columns", ())),
                    ref_table=str(fk.get("referred_table", "")),
                    ref_columns=tuple(fk.get("referred_columns", ())),
                )
                for fk in inspector.get_foreign_keys(name, schema=schema)
            )
            tables.append(
                ReflectedTable(name=name, columns=columns, primary_key=pk, foreign_keys=fks)
            )
    return tables


async def _reflect_postgres(
    source: DatasourceRef, timeout_s: float, table_allowlist: tuple[str, ...] | None = None
) -> list[ReflectedTable]:
    """Reflect a Postgres catalog. Engine per call; disposed before return."""
    engine = create_async_engine(
        source.dsn.get_secret_value(),
        poolclass=NullPool,
        connect_args={"timeout": timeout_s},
    )
    try:
        async with engine.connect() as conn:
            reflected: list[ReflectedTable] = await conn.run_sync(
                _collect_postgres, source, table_allowlist
            )
            return reflected
    finally:
        await engine.dispose()


def _reflect_oracle_sync(
    source: DatasourceRef, table_allowlist: tuple[str, ...] | None = None
) -> list[ReflectedTable]:
    """Reflect an Oracle catalog. Sync driver; always runs on the blocking bridge."""
    engine = create_oracle_engine(source.dsn.get_secret_value())
    try:
        with engine.connect() as conn:
            inspector = _inspector(conn)
            owners = (
                [source.namespace]
                if source.namespace is not None
                else sorted(
                    o
                    for o in inspector.get_schema_names()
                    if o.upper() not in _ORACLE_SYSTEM_OWNERS
                )
            )
            wanted = set(table_allowlist) if table_allowlist is not None else None
            tables: list[ReflectedTable] = []
            for owner in owners:
                names = sorted(inspector.get_table_names(schema=owner))
                if wanted is not None:
                    names = [name for name in names if name in wanted]
                for name in names:
                    try:
                        columns = tuple(
                            ReflectedColumn(
                                name=str(column["name"]),
                                data_type=str(column["type"]),
                                nullable=bool(column.get("nullable", True)),
                            )
                            for column in inspector.get_columns(name, schema=owner)
                        )
                        pk = tuple(
                            inspector.get_pk_constraint(name, schema=owner).get(
                                "constrained_columns", ()
                            )
                        )
                        fks = tuple(
                            ForeignKeyRef(
                                columns=tuple(fk.get("constrained_columns", ())),
                                ref_table=str(fk.get("referred_table", "")),
                                ref_columns=tuple(fk.get("referred_columns", ())),
                            )
                            for fk in inspector.get_foreign_keys(name, schema=owner)
                        )
                    except NoSuchTableError:
                        logger.warning(
                            "oracle table vanished mid-scan table=%s",
                            bounded(f"{owner}.{name}"),
                        )
                        continue
                    tables.append(
                        ReflectedTable(name=name, columns=columns, primary_key=pk, foreign_keys=fks)
                    )
            return tables
    finally:
        engine.dispose()


class InMemoryCatalogStore:
    """Snapshot seam over a map. Unit tests and fakes; no I/O."""

    def __init__(self, snapshots: Sequence[StoredCatalog] | None = None) -> None:
        self._snapshots: dict[tuple[str, str], StoredCatalog] = {}
        for snapshot in snapshots or ():
            self._snapshots[(snapshot.tenant_id, snapshot.datasource_id)] = snapshot

    def get(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Return the stored snapshot, or None when absent."""
        return self._snapshots.get((tenant_id, datasource_id))

    def put(self, snapshot: StoredCatalog) -> StoredCatalog:
        """Upsert one snapshot. Returns it as stored."""
        self._snapshots[(snapshot.tenant_id, snapshot.datasource_id)] = snapshot
        return snapshot

    def touch(self, tenant_id: str, datasource_id: str, at: datetime) -> None:
        """Mark a rescan that left the snapshot unchanged."""
        stored = self._snapshots.get((tenant_id, datasource_id))
        if stored is not None:
            self._snapshots[(tenant_id, datasource_id)] = stored.model_copy(
                update={"checked_at": at}
            )

    async def aget(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Async twin of get; map reads need no bridge."""
        return self.get(tenant_id, datasource_id)

    async def aput(self, snapshot: StoredCatalog) -> StoredCatalog:
        """Async twin of put; map writes need no bridge."""
        return self.put(snapshot)

    async def atouch(self, tenant_id: str, datasource_id: str, at: datetime) -> None:
        """Async twin of touch; map writes need no bridge."""
        self.touch(tenant_id, datasource_id, at)


class DatabaseCatalogService:
    """Catalog port over live catalogs. Grants gate every table; snapshots persist."""

    def __init__(
        self,
        grants: GrantPort,
        snapshots: CatalogSnapshotPort,
        config: RuntimeConfig | None = None,
    ) -> None:
        self._grants = grants
        self._snapshots = snapshots
        self._config = config or RuntimeConfig()

    @traced("runtime.db.capture")
    @timed("runtime.db.capture")
    async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
        """Capture or refresh one catalog: stored snapshot when fresh, else reflect."""
        logger.debug(
            "catalog capture requested tenant_id=%s datasource_id=%s dialect=%s force=%s",
            request.tenant_id,
            request.source.datasource_id,
            request.source.dialect.value,
            request.force_refresh,
        )
        now = datetime.now(UTC)
        max_age = (
            request.max_age_s if request.max_age_s is not None else self._config.catalog_max_age_s
        )
        stored = await self._snapshots.aget(request.tenant_id, request.source.datasource_id)
        if stored is not None and not request.force_refresh:
            age_s = (now - stored.checked_at).total_seconds()
            if age_s <= max_age:
                tables = stored.tables
                if request.table_allowlist is not None:
                    wanted = set(request.table_allowlist)
                    present = {table.table_ref.table_name for table in tables}
                    missing = sorted(wanted - present)
                    if missing:
                        logger.warning(
                            "catalog tables missing tenant_id=%s datasource_id=%s names=%s",
                            request.tenant_id,
                            request.source.datasource_id,
                            bounded(missing),
                        )
                    tables = tuple(
                        table for table in tables if table.table_ref.table_name in wanted
                    )
                logger.info(
                    "catalog snapshot reused tenant_id=%s datasource_id=%s tables=%d",
                    request.tenant_id,
                    request.source.datasource_id,
                    len(tables),
                )
                return DatabaseCatalogResult(
                    tables=tables,
                    dialect=stored.dialect,
                    reflected_at=stored.reflected_at,
                    from_snapshot=True,
                )
        try:
            reflected = await self._reflect(request.source, request.table_allowlist)
        except Exception as exc:
            mapped = map_db_error(exc, request.source.datasource_id)
            logger.exception(
                "catalog capture failed tenant_id=%s datasource_id=%s kind=%s",
                request.tenant_id,
                request.source.datasource_id,
                mapped.kind.value if isinstance(mapped, ResiliencyError) else type(mapped).__name__,
            )
            raise mapped from exc
        discovered = {table.name: table for table in reflected}
        if request.table_allowlist is not None:
            missing = sorted(set(request.table_allowlist) - set(discovered))
            if missing:
                logger.warning(
                    "catalog tables missing tenant_id=%s datasource_id=%s names=%s",
                    request.tenant_id,
                    request.source.datasource_id,
                    bounded(missing),
                )
            candidates = [
                discovered[name] for name in request.table_allowlist if name in discovered
            ]
        else:
            candidates = list(reflected)
        allowed: list[ReflectedTable] = []
        for table in candidates:
            verdict = self._grants.check(
                request.tenant_id, "db.read", request.source.datasource_id, table.name
            )
            if not verdict.allow:
                logger.warning(
                    "catalog refused tenant_id=%s datasource_id=%s table=%s reason=%s",
                    request.tenant_id,
                    request.source.datasource_id,
                    table.name,
                    verdict.reason.value,
                )
                raise DatasourceRefusedError(table.name, verdict.reason.value)
            allowed.append(table)
        ceiling = min(request.max_tables, self._config.max_tables)
        truncated = len(allowed) > ceiling
        kept = allowed[:ceiling]
        tables = reflect_to_tables(kept, request.source.datasource_id)
        if request.table_allowlist is not None:
            # Scoped captures never touch the snapshot store: a subset must
            # not overwrite the full-catalog row nor extend its freshness.
            logger.info(
                "catalog scoped tenant_id=%s datasource_id=%s tables=%d truncated=%s",
                request.tenant_id,
                request.source.datasource_id,
                len(tables),
                truncated,
            )
            return DatabaseCatalogResult(
                tables=tables,
                dialect=request.source.dialect,
                reflected_at=now,
                from_snapshot=False,
                truncated=truncated,
                limitation_code="truncated" if truncated else "",
            )
        fingerprint = fingerprint_tables(kept)
        if stored is not None and fingerprint == stored.fingerprint:
            await self._snapshots.atouch(request.tenant_id, request.source.datasource_id, now)
            logger.info(
                "catalog verified unchanged tenant_id=%s datasource_id=%s tables=%d",
                request.tenant_id,
                request.source.datasource_id,
                len(tables),
            )
            return DatabaseCatalogResult(
                tables=stored.tables,
                dialect=stored.dialect,
                reflected_at=stored.reflected_at,
                from_snapshot=True,
            )
        snapshot = StoredCatalog(
            tenant_id=request.tenant_id,
            datasource_id=request.source.datasource_id,
            dialect=request.source.dialect,
            fingerprint=fingerprint,
            tables=tables,
            reflected_at=now,
            checked_at=now,
        )
        await self._snapshots.aput(snapshot)
        verb = "rebuilt" if stored is not None else "captured"
        logger.info(
            "catalog %s tenant_id=%s datasource_id=%s tables=%d truncated=%s",
            verb,
            request.tenant_id,
            request.source.datasource_id,
            len(tables),
            truncated,
        )
        return DatabaseCatalogResult(
            tables=tables,
            dialect=request.source.dialect,
            reflected_at=now,
            from_snapshot=False,
            truncated=truncated,
            limitation_code="truncated" if truncated else "",
        )

    @traced("runtime.db.reflect")
    @timed("runtime.db.reflect")
    async def _reflect(
        self, source: DatasourceRef, table_allowlist: tuple[str, ...] | None = None
    ) -> list[ReflectedTable]:
        """Reflect one catalog, allowlisted tables only when scoped."""
        logger.debug(
            "catalog reflect sending datasource_id=%s dialect=%s scoped=%s",
            source.datasource_id,
            source.dialect.value,
            table_allowlist is not None,
        )
        if source.dialect is DatabaseDialect.ORACLE:
            return await run_blocking(_reflect_oracle_sync, source, table_allowlist)
        return await _reflect_postgres(source, self._config.db_timeout_s, table_allowlist)


@traced("runtime.db.resolve")
@timed("runtime.db.resolve")
def resolve_datasource_ref(
    profiles: ProfilePort,
    resolve_secret: Callable[[SecretRef], SecretStr | None],
    tenant_id: str,
    profile_name: str,
    datasource_id: str,
) -> DatasourceRef:
    """Build a DatasourceRef from profile scope plus the secrets chain.

    The profile supplies dialect and schema; the DSN comes from
    ``SecretRef(key=f"datasource/{datasource_id}")`` so secret material never
    touches stored rows or logs. Raises DatasourceError when the profile,
    subject, or secret is missing.
    """
    logger.debug(
        "datasource resolve requested tenant_id=%s profile=%s datasource_id=%s",
        tenant_id,
        profile_name,
        datasource_id,
    )
    profile = profiles.get(tenant_id, profile_name)
    if profile is None:
        raise DatasourceError(f"unknown profile: {profile_name} for tenant {tenant_id}")
    subject = next((s for s in profile.subjects if s.datasource_id == datasource_id), None)
    if subject is None:
        raise DatasourceError(f"datasource {datasource_id} not in scope of profile {profile_name}")
    try:
        dialect = DatabaseDialect(subject.dialect)
    except ValueError:
        raise DatasourceError(f"unsupported dialect: {subject.dialect}") from None
    secret = resolve_secret(SecretRef(key=f"datasource/{datasource_id}"))
    if secret is None:
        raise DatasourceError(f"missing DSN secret for datasource {datasource_id}")
    return DatasourceRef(
        datasource_id=datasource_id,
        dialect=dialect,
        namespace=subject.namespace,
        dsn=secret,
    )


__all__ = [
    "DatabaseDialect",
    "DatabaseCatalogPort",
    "DatabaseCatalogRequest",
    "DatabaseCatalogResult",
    "DatasourceError",
    "DatasourceRef",
    "DatasourceRefusedError",
    "InMemoryCatalogStore",
    "ReflectedColumn",
    "ReflectedTable",
    "StoredCatalog",
    "CatalogSnapshotPort",
    "DatabaseCatalogService",
    "fingerprint_tables",
    "map_db_error",
    "reflect_to_tables",
    "resolve_datasource_ref",
]
