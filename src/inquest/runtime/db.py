"""Database catalog capture. Live catalog reflection into TableSchema rows.

Phase 1 of datastore truth: connect (Postgres async, Oracle sync-on-bridge),
reflect tables/columns/keys/foreign keys, and return them as the same
``TableSchema`` shapes C05 builds from static DDL — so linking, hub ranking,
and traversal work unchanged against live database truth.

Snapshots persist in the investigations DB keyed by (tenant, datasource) with
a content fingerprint; rescans rebuild only on fingerprint mismatch. Grant
checks run per table through the injected ``GrantPort`` before any row is
returned — a refusal fails the whole capture closed.

Oracle specifics (engine, reflection, error codes) live in
``inquest.runtime.oracle``; this module keeps the generalization: models,
ports, capture orchestration, and the shared error taxonomy.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from datetime import UTC, datetime
from enum import StrEnum
from time import monotonic
from typing import Protocol, runtime_checkable
from urllib.parse import parse_qsl, urlparse

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from inquest.code_intel.catalog import grant_resource_forms, split_table_name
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
from inquest.runtime.oracle.errors import AUTH_ORACLE_CODES, oracle_code
from inquest.runtime.oracle.probe import select_one_sync
from inquest.runtime.oracle.reflect import reflect_oracle_sync

logger = get_logger(__name__)

_PG_SYSTEM_SCHEMAS = frozenset({"pg_catalog", "information_schema"})

_AUTH_SQLSTATES = ("28",)
_MISSING_CATALOG_SQLSTATES = frozenset({"3D000"})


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


class ReflectedKind(StrEnum):
    """What the database object is. Views never carry counts or probes."""

    TABLE = "table"
    VIEW = "view"
    MATERIALIZED_VIEW = "materialized_view"
    SYNONYM = "synonym"


class TableOutcome(StrEnum):
    """Per-object outcome. Absent from the result map means OK.

    RELOAD_SUSPECTED, CHURN, and ZEROED are set by count folding (poller
    ticks and inline refresh), never by capture: capture records what one
    read saw, folding judges what the trend means. A drop to zero is never
    reload-suspected on counts alone — counts cannot distinguish a purge
    from a reload — so it reports ZEROED with reset velocities instead.
    REFUSED is set by capture when grants deny one table: the table is
    excluded and recorded, and reflection continues with the rest.
    """

    OK = "ok"
    GUARDED = "guarded"
    TIMEOUT = "timeout"
    SKIPPED = "skipped"
    REFUSED = "refused"
    RELOAD_SUSPECTED = "reload-suspected"
    CHURN = "churn"
    ZEROED = "zeroed"


class FailureStage(StrEnum):
    """Capture pipeline step that produced a per-table failure. Closed vocab."""

    STRUCTURE = "structure"
    PARTITIONS = "partitions"
    COUNTS = "counts"
    EVENT_PROBE = "event-probe"
    SYNONYM_RESOLVE = "synonym-resolve"
    GRANT_ADMIT = "grant-admit"
    UNKNOWN = "unknown"


class TableFailure(BaseModel):
    """One persisted per-table failure. Retryable unit for failures-only sweeps.

    Keyed by (tenant_id, datasource_id, qualified_key); latest-wins on
    re-record, attempts incrementing per distinct run. A later success
    resolves the row instead of deleting history silently.
    """

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    datasource_id: str = Field(min_length=1)
    qualified_key: str = Field(min_length=1, description="qualified 'schema.name' or bare name.")
    stage: FailureStage = Field(description="Pipeline step that failed.")
    outcome: TableOutcome = Field(description="Non-OK outcome recorded for the table.")
    reason: str = Field(default="", description="Short reason; digests, never payloads.")
    attempts: int = Field(default=1, ge=1, description="Runs that have seen this failure.")
    first_run_id: str = Field(default="", description="Run that first recorded the failure.")
    last_run_id: str = Field(default="", description="Run that last recorded the failure.")


class TableWindowFold(BaseModel):
    """Folded velocity windows for one table. O(1) read path, no raw history.

    Rates are rows per day. A velocity stays None until two samples exist;
    on a negative cliff every window resets to zero (a reload contributes
    no hotness). Keys are qualified table keys, same as the counts map.
    """

    model_config = ConfigDict(frozen=True)

    last_count: int = Field(ge=0, description="Newest sampled row count.")
    last_ts: datetime = Field(description="When the newest sample was taken.")
    v_1h: float | None = Field(default=None, description="Hourly EWMA, rows/day.")
    v_24h: float | None = Field(default=None, description="Daily EWMA, rows/day.")
    v_7d: float | None = Field(default=None, description="Weekly EWMA, rows/day.")
    v_30d: float | None = Field(default=None, description="Monthly EWMA, rows/day.")


_WindowAlpha = {"v_1h": 0.5, "v_24h": 0.3, "v_7d": 0.15, "v_30d": 0.05}

_CLIFF_RATIO = 0.5


class FoldedSample(BaseModel):
    """One fold step. Flags name the trend; the mapper below assigns outcomes."""

    model_config = ConfigDict(frozen=True)

    fold: TableWindowFold = Field(description="Updated windows.")
    cliff: bool = Field(default=False, description="Count fell below half the prior.")
    shrinking: bool = Field(default=False, description="Every known window velocity is negative.")
    zeroed: bool = Field(
        default=False,
        description="Count dropped to zero from a nonzero prior. Never a cliff: "
        "counts alone cannot distinguish a purge from a reload.",
    )


def fold_sample(previous: TableWindowFold | None, new_count: int, new_ts: datetime) -> FoldedSample:
    """Fold one sample into windows per D5. Pure: no I/O, no clock.

    Rate is (new - old) rows per day over the elapsed time. Large alpha on
    the hourly window reacts fast, small alpha on the monthly window rides
    through sampling gaps. A non-positive elapsed time keeps the prior
    velocities: a duplicate tick is not new information.
    """
    if previous is None:
        return FoldedSample(
            fold=TableWindowFold(last_count=new_count, last_ts=new_ts),
            cliff=False,
            shrinking=False,
            zeroed=False,
        )
    elapsed_days = (new_ts - previous.last_ts).total_seconds() / 86400.0
    if elapsed_days <= 0:
        return FoldedSample(fold=previous, cliff=False, shrinking=False, zeroed=False)
    zeroed = previous.last_count > 0 and new_count == 0
    cliff = previous.last_count > 0 and new_count > 0 and new_count * 2 < previous.last_count
    rate = (new_count - previous.last_count) / elapsed_days
    windows: dict[str, float | None] = {}
    for window, alpha in _WindowAlpha.items():
        prior = getattr(previous, window)
        if zeroed or cliff:
            windows[window] = 0.0
        elif prior is None:
            windows[window] = rate
        else:
            windows[window] = alpha * rate + (1.0 - alpha) * prior
    values = [value for value in windows.values() if value is not None]
    shrinking = (
        not cliff and not zeroed and len(values) == len(_WindowAlpha) and all(v < 0 for v in values)
    )
    return FoldedSample(
        fold=TableWindowFold(last_count=new_count, last_ts=new_ts, **windows),
        cliff=cliff,
        shrinking=shrinking,
        zeroed=zeroed,
    )


def trend_outcome(folded: FoldedSample) -> TableOutcome | None:
    """Map one fold step to the poller-owned trend outcome. None clears the trend.

    Only the fold judges trends. A single read's guard signal stays in the
    capture-owned outcomes map; the two maps never share a writer.
    """
    if folded.zeroed:
        return TableOutcome.ZEROED
    if folded.cliff:
        return TableOutcome.RELOAD_SUSPECTED
    if folded.shrinking:
        return TableOutcome.CHURN
    return None


def countable_keys(snapshot: StoredCatalog) -> tuple[str, ...]:
    """Snapshot keys worth a count read. Views and synonyms stay skipped.

    The stored SKIPPED outcome is the marker: capture records it for every
    view and synonym, and the reflect primitive backstops anything older by
    returning row_count None for non-countable objects.
    """
    return tuple(
        qualified_key(table.schema_name or None, table.table_ref.table_name)
        for table in snapshot.tables
        if snapshot.outcomes.get(
            qualified_key(table.schema_name or None, table.table_ref.table_name)
        )
        is not TableOutcome.SKIPPED
    )


def _prune_signals(
    stored: StoredCatalog | None, keys: set[str]
) -> tuple[dict[str, int], dict[str, TableWindowFold], dict[str, TableOutcome]]:
    """Intersect stored signal maps with the rebuilt table set. Pure.

    Counts, windows, and trends are keyed by qualified table name; a
    structural rebuild must not carry signals for dropped tables, or dead
    keys accumulate forever. Absent snapshots yield empty maps.
    """
    if stored is None:
        return {}, {}, {}
    return (
        {key: value for key, value in stored.counts.items() if key in keys},
        {key: fold for key, fold in stored.windows.items() if key in keys},
        {key: trend for key, trend in stored.trend_outcomes.items() if key in keys},
    )


def _fold_signals_onto_unchanged(
    stored: StoredCatalog,
    *,
    counts: dict[str, int],
    counts_at: datetime | None,
    outcomes: dict[str, TableOutcome],
    trends: dict[str, TableOutcome],
    windows: dict[str, TableWindowFold],
    missing_fk_targets: tuple[str, ...],
    now: datetime,
) -> StoredCatalog | None:
    """Fold fresh signal maps into a structurally-unchanged snapshot. Pure.

    Returns an updated snapshot when any signal map moved, else None.
    Structure, fingerprint, and reflected_at never move here; only signal
    maps plus checked_at advance. Without this fold a structurally-stable
    estate drops every freshly measured count on the verified-unchanged
    fast path and serves stale outcomes forever.
    """
    if (
        counts == stored.counts
        and outcomes == dict(stored.outcomes)
        and trends == dict(stored.trend_outcomes)
        and windows == dict(stored.windows)
        and missing_fk_targets == tuple(stored.missing_fk_targets or ())
    ):
        return None
    return stored.model_copy(
        update={
            "counts": counts,
            "counts_at": counts_at,
            "outcomes": outcomes,
            "trend_outcomes": trends,
            "windows": windows,
            "missing_fk_targets": missing_fk_targets,
            "checked_at": now,
        }
    )


def _merge_tables(
    stored: tuple[TableSchema, ...],
    current: tuple[TableSchema, ...],
    refused_keys: set[str],
) -> tuple[tuple[TableSchema, ...], int, int, int]:
    """Union stored and current tables by qualified key. Current wins conflicts.

    Refused keys drop from the served set even when stored: a live grant
    denial wins over stale rows. Every other stored key missing from the
    current read is preserved — a partial read must not delete last-good
    knowledge, and no run is authoritative over another. Stored order holds
    for preserved and updated rows; new keys append in current order.
    Returns (merged, new, updated, preserved).
    """
    current_by_key = {
        qualified_key(table.table_ref.schema_name or None, table.table_ref.table_name): table
        for table in current
    }
    merged: list[TableSchema] = []
    new = updated = preserved = 0
    for table in stored:
        key = qualified_key(table.table_ref.schema_name or None, table.table_ref.table_name)
        if key in refused_keys:
            continue
        fresh = current_by_key.pop(key, None)
        if fresh is None:
            merged.append(table)
            preserved += 1
        else:
            merged.append(fresh)
            updated += 1
    for table in current:
        key = qualified_key(table.table_ref.schema_name or None, table.table_ref.table_name)
        if key in current_by_key:
            merged.append(current_by_key.pop(key))
            new += 1
    return tuple(merged), new, updated, preserved


def fold_counts_into_snapshot(
    snapshot: StoredCatalog, reflected: list[ReflectedTable], now: datetime
) -> StoredCatalog:
    """Fold one tick's reads into counts, outcomes, and trend outcomes. Pure.

    Two writers, two maps: capture-owned outcomes record what one read saw
    (a fresh OK read clears a stale guard), while poller-owned trend outcomes
    record what the fold judges (cleared only by a newer fold). Counts and
    windows move only on real samples; a read with no samples leaves the
    last-good signals untouched.
    """
    by_key = {
        qualified_key(table.schema_name or None, table.table_ref.table_name)
        for table in snapshot.tables
    }
    counts = dict(snapshot.counts)
    outcomes = dict(snapshot.outcomes)
    trends = dict(snapshot.trend_outcomes)
    windows = dict(snapshot.windows)
    sampled_any = False
    for table in reflected:
        key = qualified_key(table.schema_name or None, table.name)
        if key not in by_key:
            continue
        if table.row_count is None:
            if table.outcome is not TableOutcome.OK:
                outcomes[key] = table.outcome
            continue
        sampled_any = True
        folded = fold_sample(windows.get(key), table.row_count, now)
        windows[key] = folded.fold
        counts[key] = table.row_count
        trend = trend_outcome(folded)
        if trend is None:
            trends.pop(key, None)
        else:
            trends[key] = trend
        if table.outcome is not TableOutcome.OK:
            outcomes[key] = table.outcome
        else:
            outcomes.pop(key, None)
    return snapshot.model_copy(
        update={
            "counts": counts,
            "counts_at": now if sampled_any else snapshot.counts_at,
            "outcomes": outcomes,
            "trend_outcomes": trends,
            "windows": windows,
        }
    )


class TableSample(BaseModel):
    """One raw poll sample. Audit grain; the fold carries the read path."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    datasource_id: str = Field(min_length=1)
    schema_name: str = Field(default="", description="Empty when the dialect is schema-less.")
    table_name: str = Field(min_length=1)
    taken_at: datetime = Field(description="When the sample was taken.")
    row_count: int = Field(ge=0, description="Bounded exact count.")
    source: str = Field(default="count", description="How the count was read: count or slice.")
    duration_ms: int | None = Field(
        default=None, ge=0, description="Wall time for this table's read, when measured."
    )


class TablePartition(BaseModel):
    """One physical partition. Names and positions come from the dictionary."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Partition name as reported.")
    position: int | None = Field(default=None, ge=1, description="Dictionary order, 1-based.")
    high_value: str | None = Field(default=None, description="Range bound text, when fetched.")
    num_rows: int | None = Field(default=None, ge=0, description="Dictionary row estimate.")


class ReflectedTable(BaseModel):
    """One live table. Boundary shape; plain data for fixture-driven tests."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Table name as the database reports it.")
    schema_name: str | None = Field(
        default=None, description="Database schema or owner as reported by reflection."
    )
    kind: ReflectedKind = Field(default=ReflectedKind.TABLE, description="Object kind.")
    columns: tuple[ReflectedColumn, ...] = Field(
        default=(), description="Columns in ordinal order."
    )
    primary_key: tuple[str, ...] = Field(default=(), description="Key columns.")
    foreign_keys: tuple[ForeignKeyRef, ...] = Field(
        default=(), description="Outbound edges, reused C05 shape."
    )
    row_count: int | None = Field(
        default=None, ge=0, description="Bounded exact count, when requested and taken."
    )
    event_time_column: str | None = Field(
        default=None, description="Top event-time candidate, classified with zero queries."
    )
    event_time_max: str | None = Field(
        default=None, description="MAX(event-time) probe text, when probed."
    )
    partitions: tuple[TablePartition, ...] = Field(
        default=(), description="Physical partitions, when read."
    )
    refers_to: str | None = Field(
        default=None, description="Synonym base as qualified 'schema.name', else None."
    )
    outcome: TableOutcome = Field(
        default=TableOutcome.OK, description="Non-OK when a guard, budget, or skip fired."
    )
    failure_stage: FailureStage | None = Field(
        default=None,
        description="Pipeline step that set a non-OK outcome; None when OK or skipped by design.",
    )


class DatabaseCatalogRequest(BaseModel):
    """Capture or refresh one datasource catalog. Owned by the catalog port."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    source: DatasourceRef = Field(description="Where and how to connect.")
    table_allowlist: tuple[str, ...] | None = Field(
        default=None,
        description=(
            "Restrict capture to these tables. None scans all visible. "
            "'schema.table' pins one schema; a bare name intentionally "
            "selects every same-name schema, case-insensitively."
        ),
    )
    retry_keys: tuple[str, ...] | None = Field(
        default=None,
        description=(
            "Failures-only retry scope: qualified keys from the failure ledger. "
            "System-derived from persisted failures, never operator-supplied; "
            "None sweeps the full estate."
        ),
    )
    run_id: str = Field(
        default="",
        description="Sweep run recording this capture; empty for ad-hoc pulls.",
    )
    max_age_s: float | None = Field(
        default=None, description="Reuse a snapshot newer than this. None always rescans."
    )
    force_refresh: bool = Field(default=False, description="Ignore any stored snapshot.")
    include_counts: bool = Field(
        default=False,
        description=(
            "Also take bounded counts plus event-time and partition probes. "
            "Oracle only for now; other dialects ignore the flag. "
            "Caller-driven per the no-automatic-refresh rule."
        ),
    )
    counts_max_age: str = Field(
        default="24h",
        description=(
            "Inline count refresh threshold (D8): a snapshot read with older "
            "counts refreshes them inline within the count budget. "
            "Counts stay Oracle-only for now; other dialects never refresh."
        ),
    )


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
    grant_forms: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Admitting grant form per live table, keyed by qualified "
            "'schema.name' (bare name when schema-less). Empty on snapshot "
            "serves: those tables were admitted before this contract."
        ),
    )
    counts: dict[str, int] = Field(
        default_factory=dict,
        description="Bounded row counts, same keys as grant_forms. Empty unless requested.",
    )
    counts_at: datetime | None = Field(
        default=None, description="When counts were measured; None when never taken."
    )
    outcomes: dict[str, TableOutcome] = Field(
        default_factory=dict,
        description="Non-OK per-object outcomes only, capture-owned; absent means OK.",
    )
    trend_outcomes: dict[str, TableOutcome] = Field(
        default_factory=dict,
        description="Folded trend outcomes only, poller-owned; absent means no trend.",
    )
    event_time_columns: dict[str, str] = Field(
        default_factory=dict,
        description="Classified event-time column per table, same keys.",
    )
    event_time_max: dict[str, str] = Field(
        default_factory=dict,
        description="Probed MAX(event-time) text per table, same keys.",
    )
    missing_fk_targets: tuple[str, ...] = Field(
        default=(), description="Dangling foreign-key targets, qualified, sorted."
    )
    failures: tuple[TableFailure, ...] = Field(
        default=(),
        description="Per-table failures recorded by this capture, ledger-persisted.",
    )


class StoredCatalog(BaseModel):
    """Persisted catalog row. Storage seam shape, never a request envelope."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    datasource_id: str = Field(min_length=1)
    dialect: DatabaseDialect
    fingerprint: str = Field(min_length=1, description="Canonical catalog sha256.")
    tables: tuple[TableSchema, ...] = Field(default=())
    counts: dict[str, int] = Field(
        default_factory=dict,
        description="Last measured row counts, same keys as the result maps.",
    )
    counts_at: datetime | None = Field(
        default=None, description="When counts were measured; None when never taken."
    )
    outcomes: dict[str, TableOutcome] = Field(
        default_factory=dict,
        description="Non-OK per-object outcomes at persist time, capture-owned; absent means OK.",
    )
    trend_outcomes: dict[str, TableOutcome] = Field(
        default_factory=dict,
        description="Folded trend outcomes at persist time, poller-owned; absent means no trend.",
    )
    missing_fk_targets: tuple[str, ...] = Field(
        default=(), description="Dangling foreign-key targets at persist time."
    )
    windows: dict[str, TableWindowFold] = Field(
        default_factory=dict,
        description="Folded velocity windows per qualified table key.",
    )
    reflected_at: datetime
    checked_at: datetime


class DatasourceError(ValueError):
    """Invalid datasource shape or catalog. Fails closed, never retried."""


class DatasourceRefusedError(ValueError):
    """Grant refusal during capture. Names the table that stopped the capture."""

    def __init__(self, table: str, reason: str, forms: tuple[str, ...] = ()) -> None:
        super().__init__(f"datasource refused table: {table} ({reason})")
        self.table = table
        self.reason = reason
        self.forms = forms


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
class TableFailureStorePort(Protocol):
    """Failure ledger seam. One row per unresolved failed table, latest-wins.

    Async-only: every caller (capture, sweep worker, status routes) already
    runs on a loop, so no sync twins are needed. A later success resolves
    the row; history of attempts stays in the attempts count and run ids.
    """

    async def record_batch(self, failures: tuple[TableFailure, ...]) -> int:
        """Upsert one batch of failures. Returns rows written."""
        ...

    async def resolve_keys(self, tenant_id: str, datasource_id: str, keys: tuple[str, ...]) -> int:
        """Mark keys resolved after a successful retry. Returns rows resolved."""
        ...

    async def unresolved_for(self, tenant_id: str, datasource_id: str) -> tuple[TableFailure, ...]:
        """Retry set: every unresolved failure, ordered by key."""
        ...

    async def counts_for(self, tenant_id: str, datasource_id: str) -> dict[str, int]:
        """Unresolved counts keyed by 'stage:outcome'."""
        ...


def qualified_key(schema: str | None, name: str) -> str:
    """Map key for per-table signals. Qualified when schema reported, else bare."""
    return f"{schema}.{name}" if schema else name


_DURATION_SCALES = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def parse_duration_s(value: str) -> float:
    """Parse a bounded duration like '24h' into seconds. Pure.

    Fails closed with DatasourceError on missing units, unknown suffixes,
    and non-positive spans; the value is operator config, never a secret.
    """
    text = value.strip().casefold()
    for suffix, scale in _DURATION_SCALES.items():
        if text.endswith(suffix) and len(text) > len(suffix):
            try:
                seconds = float(text[: -len(suffix)].strip()) * scale
            except ValueError:
                raise DatasourceError(f"bad duration: {value!r}") from None
            if seconds <= 0:
                raise DatasourceError(f"bad duration: {value!r}")
            return seconds
    raise DatasourceError(f"bad duration: {value!r}")


def allowlist_wants(allowlist: tuple[str, ...], schema: str | None, name: str) -> bool:
    """Reflection scoping predicate. Bare or qualified entry, case-insensitive.

    Over-reflection is safe: admission still grant-gates every table, and
    bare entries spanning several schemas are logged by _log_allowlist_span.
    """
    for entry in allowlist:
        entry_schema, bare = split_table_name(entry)
        if bare.casefold() != name.casefold():
            continue
        if entry_schema is None or entry_schema.casefold() == (schema or "").casefold():
            return True
    return False


@traced("runtime.db.admit_tables")
@timed("runtime.db.admit_tables")
def admit_tables(
    grants: GrantPort,
    tenant_id: str,
    datasource_id: str,
    tables: list[ReflectedTable],
) -> tuple[list[ReflectedTable], dict[str, str]]:
    """Grant-gate reflected tables. Qualified form first, bare fallback.

    A qualified refusal falls back to the bare resource before failing the
    capture closed; the debug line records which form admitted each table.
    Returns the admitted tables plus the admitting form per qualified key.
    """
    logger.debug(
        "catalog grant check requested tenant_id=%s datasource_id=%s tables=%d",
        tenant_id,
        datasource_id,
        len(tables),
    )
    allowed: list[ReflectedTable] = []
    forms: dict[str, str] = {}
    for table in tables:
        schema = table.schema_name or ""
        admitted_form = ""
        tried: list[str] = []
        refusal = None
        for resource in grant_resource_forms(schema, table.name):
            tried.append(resource)
            verdict = grants.check(tenant_id, "db.read", datasource_id, resource)
            if verdict.allow:
                admitted_form = resource
                refusal = None
                break
            refusal = verdict
        if refusal is not None:
            key = qualified_key(schema or None, table.name)
            logger.warning(
                "catalog refused tenant_id=%s datasource_id=%s table=%s reason=%s",
                tenant_id,
                datasource_id,
                key,
                refusal.reason.value,
            )
            raise DatasourceRefusedError(key, refusal.reason.value, tuple(tried))
        logger.debug(
            "catalog grant admitted tenant_id=%s datasource_id=%s table=%s form=%s",
            tenant_id,
            datasource_id,
            table.name,
            admitted_form,
        )
        allowed.append(table)
        forms[qualified_key(schema or None, table.name)] = admitted_form
    logger.info(
        "catalog grants admitted tenant_id=%s datasource_id=%s tables=%d",
        tenant_id,
        datasource_id,
        len(allowed),
    )
    return allowed, forms


@traced("runtime.db.admit_tables_collecting")
@timed("runtime.db.admit_tables_collecting")
def admit_tables_collecting(
    grants: GrantPort,
    tenant_id: str,
    datasource_id: str,
    tables: list[ReflectedTable],
    run_id: str = "",
) -> tuple[list[ReflectedTable], dict[str, str], list[TableFailure]]:
    """Grant-gate reflected tables without aborting on the first refusal.

    Same qualified-first, bare-fallback check as admit_tables, but a refused
    table is recorded as a REFUSED failure and skipped instead of raising:
    one ungranted table must not destroy the whole estate read. Callers that
    need fail-closed semantics keep using admit_tables.
    """
    logger.debug(
        "catalog grant collect requested tenant_id=%s datasource_id=%s tables=%d",
        tenant_id,
        datasource_id,
        len(tables),
    )
    allowed: list[ReflectedTable] = []
    forms: dict[str, str] = {}
    refused: list[TableFailure] = []
    for table in tables:
        schema = table.schema_name or ""
        admitted_form = ""
        tried: list[str] = []
        refusal = None
        for resource in grant_resource_forms(schema, table.name):
            tried.append(resource)
            verdict = grants.check(tenant_id, "db.read", datasource_id, resource)
            if verdict.allow:
                admitted_form = resource
                refusal = None
                break
            refusal = verdict
        key = qualified_key(schema or None, table.name)
        if refusal is not None:
            logger.warning(
                "catalog refused tenant_id=%s datasource_id=%s table=%s reason=%s",
                tenant_id,
                datasource_id,
                key,
                refusal.reason.value,
            )
            refused.append(
                TableFailure(
                    tenant_id=tenant_id,
                    datasource_id=datasource_id,
                    qualified_key=key,
                    stage=FailureStage.GRANT_ADMIT,
                    outcome=TableOutcome.REFUSED,
                    reason=refusal.reason.value,
                    first_run_id=run_id,
                    last_run_id=run_id,
                )
            )
            continue
        logger.debug(
            "catalog grant admitted tenant_id=%s datasource_id=%s table=%s form=%s",
            tenant_id,
            datasource_id,
            table.name,
            admitted_form,
        )
        allowed.append(table)
        forms[key] = admitted_form
    logger.info(
        "catalog grants collected tenant_id=%s datasource_id=%s allowed=%d refused=%d",
        tenant_id,
        datasource_id,
        len(allowed),
        len(refused),
    )
    return allowed, forms, refused


@runtime_checkable
class DatabaseCatalogPort(Protocol):
    """Capture a datasource catalog. Live truth, grant-gated per table."""

    async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
        """Return the catalog: stored snapshot when fresh, else reflect and store."""
        ...

    async def read_snapshot(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Return the stored snapshot without reflecting. None when never captured."""
        ...


def fingerprint_tables(tables: Sequence[ReflectedTable]) -> str:
    """Canonical catalog hash. Order-insensitive; structure only, never row counts."""
    canonical = sorted(
        (
            table.schema_name,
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
            table_ref=TableRef(
                datasource_id=datasource_id,
                schema_name=table.schema_name,
                table_name=table.name,
            ),
            columns=tuple(
                ColumnSchema(name=column.name, data_type=column.data_type, nullable=column.nullable)
                for column in table.columns
            ),
            primary_key=tuple(table.primary_key),
            foreign_keys=tuple(table.foreign_keys),
        )
        for table in tables
    )


ORACLE_TEMPORAL_TYPES = frozenset(
    {
        "DATE",
        "TIMESTAMP",
        "TIMESTAMP WITH TIME ZONE",
        "TIMESTAMP WITH LOCAL TIME ZONE",
    }
)
"""Oracle temporal type heads, matched case-insensitively by prefix."""

POSTGRES_TEMPORAL_TYPES = frozenset(
    {
        "DATE",
        "TIMESTAMP",
        "TIMESTAMP WITH TIME ZONE",
        "TIMESTAMP WITHOUT TIME ZONE",
        "TIMESTAMPTZ",
        "TIMETZ",
        "TIME",
    }
)
"""Postgres temporal type heads, matched case-insensitively by prefix."""

_EVENT_TIME_NAME_SUFFIXES = ("_AT", "_ON", "_TIME", "_DATE", "_TS", "_DT")
_EVENT_TIME_NAME_PREFIXES = ("CREATED", "UPDATED", "MODIFIED", "EVENT_")


def _is_temporal(data_type: str, temporal_types: frozenset[str]) -> bool:
    """Type-head match ignoring precision and zone suffixes."""
    head = data_type.strip().upper()
    return any(
        head == known or head.startswith(f"{known}(") or head.startswith(f"{known} ")
        for known in temporal_types
    )


def _looks_event_time(name: str) -> bool:
    """Name-pattern match: temporal affixes, never bare 'AT' or 'TIME'."""
    upper = name.strip().upper()
    return upper.endswith(_EVENT_TIME_NAME_SUFFIXES) or upper.startswith(_EVENT_TIME_NAME_PREFIXES)


@traced("runtime.db.classify_event_time")
@timed("runtime.db.classify_event_time")
def classify_event_time(
    columns: tuple[ReflectedColumn, ...], temporal_types: frozenset[str]
) -> str | None:
    """Top event-time candidate: first temporal column whose name also fits.

    Zero extra queries; ordinal order wins. None when nothing qualifies.
    """
    logger.debug("event-time classification requested columns=%d", len(columns))
    for column in columns:
        if _is_temporal(column.data_type, temporal_types) and _looks_event_time(column.name):
            logger.info("event-time classified columns=%d candidate=%s", len(columns), column.name)
            return column.name
    logger.info("event-time classified columns=%d candidate=none", len(columns))
    return None


@traced("runtime.db.select_recent_partitions")
@timed("runtime.db.select_recent_partitions")
def select_recent_partitions(
    partitions: tuple[TablePartition, ...], limit: int
) -> tuple[TablePartition, ...]:
    """Newest partitions by dictionary position, bounded. Position-less sorts last."""
    logger.debug("partition slice requested partitions=%d limit=%d", len(partitions), limit)
    ordered = sorted(partitions, key=lambda part: (part.position is None, -(part.position or 0)))
    kept = tuple(ordered[:limit])
    logger.info("partition slice selected partitions=%d kept=%d", len(partitions), len(kept))
    return kept


@traced("runtime.db.missing_fk_targets")
@timed("runtime.db.missing_fk_targets")
def find_missing_fk_targets(tables: list[ReflectedTable]) -> tuple[str, ...]:
    """Dangling foreign-key targets, qualified dotted and sorted.

    A qualified ref must hit exactly; an unqualified ref resolves in its own
    schema first, then anywhere when unique. Anything else lands here instead
    of silently pointing nowhere.
    """
    logger.debug("missing-target scan requested tables=%d", len(tables))
    pairs = {((t.schema_name or "").casefold(), t.name.casefold()) for t in tables}
    name_counts: dict[str, int] = {}
    for _, bare in pairs:
        name_counts[bare] = name_counts.get(bare, 0) + 1
    missing: set[str] = set()
    for table in tables:
        own_schema = (table.schema_name or "").casefold()
        for foreign in table.foreign_keys:
            entry_schema, bare = split_table_name(foreign.ref_table)
            wanted = bare.casefold()
            if entry_schema is not None:
                if (entry_schema.casefold(), wanted) in pairs:
                    continue
            elif (own_schema, wanted) in pairs:
                continue
            elif name_counts.get(wanted, 0) == 1:
                continue
            missing.add(f"{entry_schema}.{bare}" if entry_schema else bare)
    result = tuple(sorted(missing, key=str.casefold))
    logger.info(
        "missing foreign-key targets scanned tables=%d missing=%d",
        len(tables),
        len(result),
    )
    return result


@traced("runtime.db.budgeted_call")
@timed("runtime.db.budgeted_call")
def run_with_budget[T](fn: Callable[[], T], timeout_s: float, *, label: str = "") -> T:
    """Run fn with a wall-clock budget. TimeoutError on overrun, never silent.

    The worker thread cannot be killed: callers must pass functions that abort
    server-side (e.g. driver call timeouts) so overruns release promptly.
    """
    if timeout_s <= 0:
        raise ValueError(f"budget must be positive, got timeout_s={timeout_s}")
    logger.debug("budgeted call requested label=%s timeout_s=%s", label, timeout_s)
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        future = pool.submit(fn)
        try:
            outcome = future.result(timeout=timeout_s)
        except FuturesTimeoutError:
            future.cancel()
            raise TimeoutError(f"budget exhausted label={label} timeout_s={timeout_s}") from None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    logger.info("budgeted call completed label=%s", label)
    return outcome


def _allowlist_matches(table: TableSchema, requested: str) -> bool:
    """Match a bare name across schemas or a qualified name exactly.

    A bare entry intentionally selects every same-name schema (legacy scope
    semantics); qualification pins one. Case-insensitive, quoting ignored.
    """
    schema, name = split_table_name(requested)
    if table.table_ref.table_name.casefold() != name.casefold():
        return False
    return schema is None or table.schema_name.casefold() == schema.casefold()


def _reflected_allowlist_matches(table: ReflectedTable, requested: str) -> bool:
    """Live-table twin of the snapshot matcher above."""
    schema, name = split_table_name(requested)
    if table.name.casefold() != name.casefold():
        return False
    return schema is None or (table.schema_name or "").casefold() == schema.casefold()


def _log_allowlist_span(
    catalog: list[tuple[str | None, str]],
    allowlist: tuple[str, ...],
    tenant_id: str,
    datasource_id: str,
) -> None:
    """Name bare entries that span several schemas, once per capture."""
    for entry in allowlist:
        entry_schema, bare = split_table_name(entry)
        if entry_schema is not None:
            continue
        schemas = sorted(
            {schema or "" for schema, name in catalog if name.casefold() == bare.casefold()}
        )
        if len(schemas) > 1:
            logger.info(
                "catalog allowlist spans schemas tenant_id=%s datasource_id=%s entry=%s schemas=%s",
                tenant_id,
                datasource_id,
                entry,
                bounded(schemas),
            )


def _stored_event_time_columns(
    tables: tuple[TableSchema, ...], dialect: DatabaseDialect
) -> dict[str, str]:
    """Classify event-time columns on stored tables. Zero queries, dialect-aware."""
    temporal = (
        ORACLE_TEMPORAL_TYPES if dialect is DatabaseDialect.ORACLE else POSTGRES_TEMPORAL_TYPES
    )
    found: dict[str, str] = {}
    for table in tables:
        hit = classify_event_time(
            tuple(
                ReflectedColumn(name=c.name, data_type=c.data_type, nullable=c.nullable)
                for c in table.columns
            ),
            temporal,
        )
        if hit is not None:
            found[qualified_key(table.table_ref.schema_name, table.table_ref.table_name)] = hit
    return found


def _allowlist_missing(tables: Sequence[TableSchema], requested: tuple[str, ...]) -> list[str]:
    """Return allowlist entries with no matching reflected table."""
    return [
        item for item in requested if not any(_allowlist_matches(table, item) for table in tables)
    ]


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
    code = oracle_code(exc)
    if code is not None and code in AUTH_ORACLE_CODES:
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
    tables: list[ReflectedTable] = []
    for schema in schemas:
        names = sorted(inspector.get_table_names(schema=schema))
        if table_allowlist is not None:
            names = [name for name in names if allowlist_wants(table_allowlist, schema, name)]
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
                ReflectedTable(
                    name=name,
                    schema_name=schema,
                    columns=columns,
                    primary_key=pk,
                    foreign_keys=fks,
                )
            )
    return tables


async def run_select_one(source: DatasourceRef, timeout_s: float) -> None:
    """Prove one database answers SELECT 1. Raises on any failure.

    The dialect dispatch lives here behind the catalog seam: callers pass a
    ref and never utter dialect SQL or build dialect engines — the Bridge
    pattern in house port terms. Callers enforce the overall
    budget; the connect args carry the per-attempt timeout.
    """
    if source.dialect is DatabaseDialect.ORACLE:
        await run_blocking(select_one_sync, source.dsn.get_secret_value())
        return
    engine = create_async_engine(
        source.dsn.get_secret_value(),
        poolclass=NullPool,
        connect_args={"timeout": timeout_s},
    )
    try:
        async with engine.connect() as conn:
            value = await conn.scalar(text("SELECT 1"))
            if value != 1:
                raise ResiliencyError(FailureKind.UNAVAILABLE, "unexpected probe row")
    finally:
        await engine.dispose()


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


def _quote_ident(value: str) -> str:
    """Quote one Postgres identifier. Embedded quotes double, never dropped."""
    return '"' + value.replace('"', '""') + '"'


@traced("runtime.db.postgres_counts")
@timed("runtime.db.postgres_counts")
async def reflect_postgres_counts(
    source: DatasourceRef,
    keys: Sequence[str],
    *,
    count_timeout_s: float,
    count_budget_s: float,
    connect_timeout_s: float = 30.0,
) -> list[ReflectedTable]:
    """Count Postgres tables with per-table and global budgets. Engine per call.

    Each key is a qualified ``schema.table`` or bare table name. A table that
    exhausts its slice reports TIMEOUT with no count; later tables report
    TIMEOUT once the global budget is spent. Auth and connectivity failures
    raise through map_db_error at the caller, never as per-table outcomes.
    """
    logger.debug(
        "postgres counts requested datasource_id=%s tables=%d",
        source.datasource_id,
        len(keys),
    )
    engine = create_async_engine(
        source.dsn.get_secret_value(),
        poolclass=NullPool,
        connect_args={"timeout": connect_timeout_s},
    )
    reflected: list[ReflectedTable] = []
    deadline = monotonic() + count_budget_s
    try:
        async with engine.connect() as conn:
            for key in keys:
                schema, name = split_table_name(key)
                remaining = deadline - monotonic()
                if remaining <= 0:
                    reflected.append(
                        ReflectedTable(
                            name=name,
                            schema_name=schema,
                            row_count=None,
                            outcome=TableOutcome.TIMEOUT,
                        )
                    )
                    continue
                table_sql = (
                    f"{_quote_ident(schema)}.{_quote_ident(name)}" if schema else _quote_ident(name)
                )
                eff = min(count_timeout_s, remaining)
                try:
                    value = await asyncio.wait_for(
                        conn.scalar(text(f"SELECT COUNT(*) FROM {table_sql}")),
                        timeout=eff,
                    )
                except TimeoutError:
                    logger.warning(
                        "postgres count timed out datasource_id=%s table=%s",
                        source.datasource_id,
                        key,
                        exc_info=True,
                    )
                    reflected.append(
                        ReflectedTable(
                            name=name,
                            schema_name=schema,
                            row_count=None,
                            outcome=TableOutcome.TIMEOUT,
                        )
                    )
                    continue
                if value is None:
                    reflected.append(
                        ReflectedTable(
                            name=name,
                            schema_name=schema,
                            row_count=None,
                            outcome=TableOutcome.TIMEOUT,
                        )
                    )
                    continue
                reflected.append(
                    ReflectedTable(name=name, schema_name=schema, row_count=int(value))
                )
    finally:
        await engine.dispose()
    logger.info(
        "postgres counts completed datasource_id=%s tables=%d counted=%d",
        source.datasource_id,
        len(reflected),
        sum(1 for table in reflected if table.row_count is not None),
    )
    return reflected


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
        failures: TableFailureStorePort | None = None,
    ) -> None:
        self._grants = grants
        self._snapshots = snapshots
        self._config = config or RuntimeConfig()
        self._failures = failures

    def _counts_stale(
        self, stored: StoredCatalog, request: DatabaseCatalogRequest, now: datetime
    ) -> bool:
        """Whether a snapshot read owes an inline count refresh per D8.

        Counts stay Oracle-only: other dialects have no count primitive, so
        their counts never go stale. Absent counts refresh only when asked;
        present counts refresh whenever older than counts_max_age.
        """
        if request.source.dialect is not DatabaseDialect.ORACLE:
            return False
        if stored.counts_at is None:
            # Unknown age counts as maximally stale; absent counts refresh
            # only when the caller asked for them.
            return bool(stored.counts) or request.include_counts
        if not stored.counts:
            return request.include_counts
        max_age_s = parse_duration_s(request.counts_max_age)
        return (now - stored.counts_at).total_seconds() > max_age_s

    async def _refresh_counts_inline(
        self, request: DatabaseCatalogRequest, stored: StoredCatalog, now: datetime
    ) -> StoredCatalog | None:
        """Fold one bounded count pass into the stored snapshot. None on failure.

        Structure, fingerprint, and reflected_at never move; only counts,
        counts_at, outcomes, and windows change. A failed refresh serves
        last-good signals instead of failing the read — availability over
        freshness, loudly logged.
        """
        keys = countable_keys(stored)
        if not keys:
            return None
        logger.debug(
            "catalog counts refreshing tenant_id=%s datasource_id=%s tables=%d",
            request.tenant_id,
            request.source.datasource_id,
            len(keys),
        )
        try:
            reflected = await self._reflect(
                request.source,
                keys,
                count_timeout_s=self._config.count_timeout_s,
                count_budget_s=self._config.count_budget_s,
            )
        except Exception:
            logger.exception(
                "catalog counts refresh failed tenant_id=%s datasource_id=%s",
                request.tenant_id,
                request.source.datasource_id,
            )
            return None
        updated = fold_counts_into_snapshot(stored, reflected, now)
        await self._snapshots.aput(updated)
        logger.info(
            "catalog counts refreshed tenant_id=%s datasource_id=%s tables=%d",
            request.tenant_id,
            request.source.datasource_id,
            len(updated.counts),
        )
        return updated

    @traced("runtime.db.read_snapshot")
    @timed("runtime.db.read_snapshot")
    async def read_snapshot(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Return the stored snapshot without reflecting. None when never captured."""
        stored = await self._snapshots.aget(tenant_id, datasource_id)
        logger.debug(
            "catalog snapshot read tenant_id=%s datasource_id=%s found=%s",
            tenant_id,
            datasource_id,
            stored is not None,
        )
        return stored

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
                if self._counts_stale(stored, request, now):
                    refreshed = await self._refresh_counts_inline(request, stored, now)
                    if refreshed is not None:
                        stored = refreshed
                tables = stored.tables
                if request.table_allowlist is not None:
                    missing = _allowlist_missing(tables, request.table_allowlist)
                    if missing:
                        logger.warning(
                            "catalog tables missing tenant_id=%s datasource_id=%s names=%s",
                            request.tenant_id,
                            request.source.datasource_id,
                            bounded(missing),
                        )
                    _log_allowlist_span(
                        [(t.table_ref.schema_name, t.table_ref.table_name) for t in tables],
                        request.table_allowlist,
                        request.tenant_id,
                        request.source.datasource_id,
                    )
                    tables = tuple(
                        table
                        for table in tables
                        if any(
                            _allowlist_matches(table, requested)
                            for requested in request.table_allowlist
                        )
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
                    event_time_columns=_stored_event_time_columns(tables, stored.dialect),
                    counts=dict(stored.counts),
                    counts_at=stored.counts_at,
                    outcomes=dict(stored.outcomes),
                    trend_outcomes=dict(stored.trend_outcomes),
                    missing_fk_targets=tuple(stored.missing_fk_targets),
                )
        scope = request.retry_keys if request.retry_keys is not None else request.table_allowlist
        try:
            reflected = await self._reflect(
                request.source,
                scope,
                count_timeout_s=self._config.count_timeout_s if request.include_counts else None,
                count_budget_s=self._config.count_budget_s if request.include_counts else None,
            )
        except Exception as exc:
            mapped = map_db_error(exc, request.source.datasource_id)
            logger.exception(
                "catalog capture failed tenant_id=%s datasource_id=%s kind=%s",
                request.tenant_id,
                request.source.datasource_id,
                mapped.kind.value if isinstance(mapped, ResiliencyError) else type(mapped).__name__,
            )
            raise mapped from exc
        if scope is not None:
            missing = [
                requested
                for requested in scope
                if not any(_reflected_allowlist_matches(table, requested) for table in reflected)
            ]
            if missing:
                logger.warning(
                    "catalog tables missing tenant_id=%s datasource_id=%s names=%s",
                    request.tenant_id,
                    request.source.datasource_id,
                    bounded(missing),
                )
            _log_allowlist_span(
                [(t.schema_name, t.name) for t in reflected],
                scope,
                request.tenant_id,
                request.source.datasource_id,
            )
            candidates = [
                table
                for table in reflected
                if any(_reflected_allowlist_matches(table, requested) for requested in scope)
            ]
        else:
            candidates = list(reflected)
        allowed, grant_forms, refused = admit_tables_collecting(
            self._grants,
            request.tenant_id,
            request.source.datasource_id,
            candidates,
            request.run_id,
        )
        # No ceiling: every admitted table is processed. The estate is the
        # working set, and an artificial cut would silently drop knowledge
        # the loop needs. Per-schema caps were never a concept; none exist.
        kept = allowed
        kept_keys = {qualified_key(table.schema_name, table.name) for table in kept}
        refused_keys = {failure.qualified_key for failure in refused}
        succeeded_keys = {
            qualified_key(table.schema_name, table.name)
            for table in kept
            if table.outcome is TableOutcome.OK
        }
        grant_forms = {key: form for key, form in grant_forms.items() if key in kept_keys}
        counts = {
            qualified_key(table.schema_name, table.name): table.row_count
            for table in kept
            if table.row_count is not None
        }
        outcomes: dict[str, TableOutcome] = {
            qualified_key(table.schema_name, table.name): table.outcome
            for table in kept
            if table.outcome is not TableOutcome.OK
        }
        for failure in refused:
            outcomes.setdefault(failure.qualified_key, TableOutcome.REFUSED)
        failures: list[TableFailure] = list(refused)
        for table in kept:
            if table.outcome in (TableOutcome.OK, TableOutcome.SKIPPED):
                continue
            key = qualified_key(table.schema_name, table.name)
            failures.append(
                TableFailure(
                    tenant_id=request.tenant_id,
                    datasource_id=request.source.datasource_id,
                    qualified_key=key,
                    stage=table.failure_stage or FailureStage.UNKNOWN,
                    outcome=table.outcome,
                    first_run_id=request.run_id,
                    last_run_id=request.run_id,
                )
            )
        await self._persist_failures(request, failures, tuple(sorted(succeeded_keys)))
        event_time_columns = {
            qualified_key(table.schema_name, table.name): table.event_time_column
            for table in kept
            if table.event_time_column is not None
        }
        event_time_max = {
            qualified_key(table.schema_name, table.name): table.event_time_max
            for table in kept
            if table.event_time_max is not None
        }
        live_missing = find_missing_fk_targets(kept)
        if request.table_allowlist is not None:
            # Scoped captures never touch the snapshot store: a subset must
            # not overwrite the full-catalog row nor extend its freshness.
            subset_tables = reflect_to_tables(kept, request.source.datasource_id)
            logger.info(
                "catalog scoped tenant_id=%s datasource_id=%s tables=%d",
                request.tenant_id,
                request.source.datasource_id,
                len(subset_tables),
            )
            return DatabaseCatalogResult(
                tables=subset_tables,
                dialect=request.source.dialect,
                reflected_at=now,
                from_snapshot=False,
                truncated=False,
                limitation_code="",
                grant_forms=grant_forms,
                counts=counts,
                counts_at=now if request.include_counts else None,
                outcomes=outcomes,
                # Scoped pulls never fold: trends always ride the stored map,
                # while counts carry only what this pull measured.
                trend_outcomes=dict(stored.trend_outcomes) if stored is not None else {},
                event_time_columns=event_time_columns,
                event_time_max=event_time_max,
                missing_fk_targets=tuple(sorted(set(live_missing))),
                failures=tuple(failures),
            )
        # Merge, never replace: the current read refreshes what it saw,
        # preserved rows keep last-good knowledge, and refused keys drop
        # even when stored — a live denial wins over stale rows. No run is
        # authoritative over another; deletion propagates only by erasure.
        current_tables = reflect_to_tables(kept, request.source.datasource_id)
        if stored is None:
            merged_tables = current_tables
            merged_new, merged_updated, merged_preserved = len(current_tables), 0, 0
            stored_counts: dict[str, int] = {}
            stored_outcomes: dict[str, TableOutcome] = {}
            stored_counts_at: datetime | None = None
            stored_missing: tuple[str, ...] = ()
        else:
            merged_tables, merged_new, merged_updated, merged_preserved = _merge_tables(
                stored.tables, current_tables, refused_keys
            )
            stored_counts = {
                key: value for key, value in stored.counts.items() if key not in refused_keys
            }
            stored_outcomes = {
                key: value
                for key, value in stored.outcomes.items()
                if key not in succeeded_keys and key not in refused_keys
            }
            stored_counts_at = stored.counts_at
            stored_missing = tuple(stored.missing_fk_targets or ())
        merged_keys = {
            qualified_key(table.table_ref.schema_name or None, table.table_ref.table_name)
            for table in merged_tables
        }
        merged_outcomes = dict(stored_outcomes)
        merged_outcomes.update(outcomes)
        pruned_counts, pruned_windows, pruned_trends = _prune_signals(stored, merged_keys)
        if request.include_counts:
            # Current samples win; preserved keys keep last-good counts, so a
            # timed-out tick no longer wipes signals it never measured.
            served_counts = dict(pruned_counts)
            served_counts.update(counts)
            served_counts_at = now if counts else stored_counts_at
        else:
            # Structure-only refresh preserves last-good counts for live tables.
            served_counts = pruned_counts
            served_counts_at = stored_counts_at
        missing_fk_targets = tuple(
            sorted(set(live_missing) | {name for name in stored_missing if name in merged_keys})
        )
        logger.info(
            "catalog merged tenant_id=%s datasource_id=%s new=%d updated=%d "
            "preserved=%d refused_dropped=%d",
            request.tenant_id,
            request.source.datasource_id,
            merged_new,
            merged_updated,
            merged_preserved,
            len(refused_keys & set(stored_counts)),
        )
        tables = merged_tables
        # Failures-only retries merge like full captures: the retried keys
        # refresh in place while preserved rows carry the rest.
        # The fingerprint covers only the live read, not the merged store:
        # it is the drift signal and read audit, while tables carry merged
        # knowledge. A retry subset therefore always rebuilds.
        fingerprint = fingerprint_tables(kept)
        if stored is not None and request.retry_keys is None and fingerprint == stored.fingerprint:
            await self._snapshots.atouch(request.tenant_id, request.source.datasource_id, now)
            logger.info(
                "catalog verified unchanged tenant_id=%s datasource_id=%s tables=%d",
                request.tenant_id,
                request.source.datasource_id,
                len(tables),
            )
            # Structure is unchanged, but this read may carry newer signals
            # than the stored row: fold the merged maps in so a
            # structurally-stable estate still advances its counts and
            # clears resolved outcomes instead of serving them stale.
            folded = _fold_signals_onto_unchanged(
                stored,
                counts=served_counts,
                counts_at=served_counts_at,
                outcomes=merged_outcomes,
                trends=dict(pruned_trends),
                windows=dict(pruned_windows),
                missing_fk_targets=missing_fk_targets,
                now=now,
            )
            if folded is not None:
                await self._snapshots.aput(folded)
                logger.info(
                    "catalog signals folded tenant_id=%s datasource_id=%s tables=%d",
                    request.tenant_id,
                    request.source.datasource_id,
                    len(tables),
                )
                stored = folded
            if self._counts_stale(stored, request, now):
                refreshed = await self._refresh_counts_inline(request, stored, now)
                if refreshed is not None:
                    stored = refreshed
            return DatabaseCatalogResult(
                tables=stored.tables,
                dialect=stored.dialect,
                reflected_at=stored.reflected_at,
                from_snapshot=True,
                event_time_columns=_stored_event_time_columns(stored.tables, stored.dialect),
                counts=dict(stored.counts),
                counts_at=stored.counts_at,
                outcomes=dict(stored.outcomes),
                trend_outcomes=dict(stored.trend_outcomes),
                missing_fk_targets=tuple(stored.missing_fk_targets),
                failures=tuple(failures),
            )
        snapshot = StoredCatalog(
            tenant_id=request.tenant_id,
            datasource_id=request.source.datasource_id,
            dialect=request.source.dialect,
            fingerprint=fingerprint,
            tables=tables,
            counts=served_counts,
            counts_at=served_counts_at,
            outcomes=merged_outcomes,
            trend_outcomes=pruned_trends,
            windows=pruned_windows,
            missing_fk_targets=missing_fk_targets,
            reflected_at=now,
            checked_at=now,
        )
        await self._snapshots.aput(snapshot)
        verb = "rebuilt" if stored is not None else "captured"
        logger.info(
            "catalog %s tenant_id=%s datasource_id=%s tables=%d",
            verb,
            request.tenant_id,
            request.source.datasource_id,
            len(tables),
        )
        return DatabaseCatalogResult(
            tables=tables,
            dialect=request.source.dialect,
            reflected_at=now,
            from_snapshot=False,
            truncated=False,
            limitation_code="",
            grant_forms=grant_forms,
            counts=served_counts,
            counts_at=served_counts_at,
            outcomes=merged_outcomes,
            trend_outcomes=dict(pruned_trends),
            event_time_columns=event_time_columns,
            event_time_max=event_time_max,
            missing_fk_targets=missing_fk_targets,
            failures=tuple(failures),
        )

    async def _persist_failures(
        self,
        request: DatabaseCatalogRequest,
        failures: list[TableFailure],
        succeeded: tuple[str, ...],
    ) -> None:
        """Record failures and resolve successes. Fail-open: never fails capture.

        Scoped pulls (except failures-only retries) skip the ledger: a subset
        must not rewrite the estate-wide retry set.
        """
        if self._failures is None:
            return
        if request.table_allowlist is not None and request.retry_keys is None:
            return
        try:
            if failures:
                await self._failures.record_batch(tuple(failures))
            if succeeded:
                await self._failures.resolve_keys(
                    request.tenant_id, request.source.datasource_id, succeeded
                )
        except Exception:
            logger.warning(
                "catalog failures unwritten tenant_id=%s datasource_id=%s failures=%d",
                request.tenant_id,
                request.source.datasource_id,
                len(failures),
                exc_info=True,
            )
        else:
            logger.debug(
                "catalog failures recorded tenant_id=%s datasource_id=%s failures=%d",
                request.tenant_id,
                request.source.datasource_id,
                len(failures),
            )

    @traced("runtime.db.failures_for")
    @timed("runtime.db.failures_for")
    async def failures_for(self, tenant_id: str, datasource_id: str) -> tuple[TableFailure, ...]:
        """Unresolved ledger rows for status display and retry. Empty when unwired."""
        if self._failures is None:
            return ()
        return await self._failures.unresolved_for(tenant_id, datasource_id)

    @traced("runtime.db.failure_counts")
    @timed("runtime.db.failure_counts")
    async def failure_counts_for(self, tenant_id: str, datasource_id: str) -> dict[str, int]:
        """Unresolved counts keyed by 'stage:outcome'. Empty when unwired."""
        if self._failures is None:
            return {}
        return await self._failures.counts_for(tenant_id, datasource_id)

    @traced("runtime.db.reflect")
    @timed("runtime.db.reflect")
    async def _reflect(
        self,
        source: DatasourceRef,
        table_allowlist: tuple[str, ...] | None = None,
        count_timeout_s: float | None = None,
        count_budget_s: float | None = None,
    ) -> list[ReflectedTable]:
        """Reflect one catalog, allowlisted tables only when scoped.

        Counts travel only for Oracle with an explicit timeout; other
        dialects ignore the flag and reflect structure only.
        """
        logger.debug(
            "catalog reflect sending datasource_id=%s dialect=%s scoped=%s counts=%s",
            source.datasource_id,
            source.dialect.value,
            table_allowlist is not None,
            count_timeout_s is not None,
        )
        if source.dialect is DatabaseDialect.ORACLE:
            return await run_blocking(
                reflect_oracle_sync,
                source,
                table_allowlist,
                count_timeout_s=count_timeout_s,
                count_budget_s=count_budget_s,
                partition_slice_limit=self._config.count_partition_slices,
            )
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
    "ORACLE_TEMPORAL_TYPES",
    "POSTGRES_TEMPORAL_TYPES",
    "ReflectedColumn",
    "ReflectedKind",
    "ReflectedTable",
    "StoredCatalog",
    "TableFailure",
    "TableFailureStorePort",
    "TableOutcome",
    "TablePartition",
    "FailureStage",
    "CatalogSnapshotPort",
    "DatabaseCatalogService",
    "admit_tables",
    "admit_tables_collecting",
    "allowlist_wants",
    "classify_event_time",
    "find_missing_fk_targets",
    "fingerprint_tables",
    "map_db_error",
    "qualified_key",
    "reflect_postgres_counts",
    "reflect_to_tables",
    "resolve_datasource_ref",
    "run_select_one",
    "run_with_budget",
    "select_recent_partitions",
]
