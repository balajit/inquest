"""Hourly stats poller. Count refresh on a cheap cadence, never a rescan.

Each tick enrolls verified-plus-swept datasources (a snapshot row exists and
the datasource is verified and not opted out), skips running sweeps, and per
table takes a guarded count read within the shared count timeout and budget.
One transaction per target dual-writes raw samples plus folded windows; the
poller never flips verified and never touches structure. Dead credentials
surface as loud failures on the tick report, never silent skips.

Oracle and Postgres count; other dialects log the skip and move on.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from inquest.foundation.http.core.blocking import run_blocking
from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency import AuthFailedError
from inquest.foundation.telemetry import timed, traced
from inquest.operator.credentials import CredentialStorePort
from inquest.operator.datasources import TenantDatasource, resolve_dsn
from inquest.operator.model import Tenant
from inquest.operator.sweep import sweep_summary_for
from inquest.runtime.config import RuntimeConfig
from inquest.runtime.db import (
    DatabaseDialect,
    DatasourceRef,
    ReflectedTable,
    StoredCatalog,
    TableSample,
    countable_keys,
    fold_counts_into_snapshot,
    map_db_error,
    qualified_key,
)
from inquest.runtime.oracle.reflect import reflect_oracle_sync
from inquest.runtime.signals import SignalsPublisher

logger = get_logger(__name__)

_SKIP_DISABLED = "disabled"
_SKIP_SWEEP_RUNNING = "sweep-running"
_SKIP_NO_SNAPSHOT = "no-snapshot"
_SKIP_UNSUPPORTED_DIALECT = "unsupported-dialect"
_SKIP_DELETED = "deleted"


class PollTarget(BaseModel):
    """One enrolled datasource. Secrets ride the ref, never the report."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    datasource_id: str = Field(min_length=1)
    source: DatasourceRef = Field(description="Live connection for sampling.")


class PollTargetResult(BaseModel):
    """What one target did on a tick. Closed decision vocabulary."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    datasource_id: str = Field(min_length=1)
    decision: str = Field(description="sampled, skipped:<reason>, or failed:<reason>.")
    samples: int = Field(default=0, ge=0)


class PollTickReport(BaseModel):
    """One tick across every enrolled target. Failures are loud, never silent."""

    model_config = ConfigDict(frozen=True)

    at: datetime = Field(description="When the tick ran.")
    targets: tuple[PollTargetResult, ...] = Field(default=())


def plan_poll(
    *,
    disabled: bool,
    sweep_running: bool,
    snapshot_present: bool,
    oracle: bool,
    postgres: bool = False,
) -> str:
    """Pure skip-rule planner. Returns sampled or skipped:<reason>.

    Order matters: an explicit opt-out wins over every other state, then the
    running sweep (sampling under a rescan double-reads the estate), then
    missing snapshots (nothing to fold against), then dialect support.
    Oracle and Postgres count; every other dialect skips.
    """
    if disabled:
        return f"skipped:{_SKIP_DISABLED}"
    if sweep_running:
        return f"skipped:{_SKIP_SWEEP_RUNNING}"
    if not snapshot_present:
        return f"skipped:{_SKIP_NO_SNAPSHOT}"
    if not (oracle or postgres):
        return f"skipped:{_SKIP_UNSUPPORTED_DIALECT}"
    return "sampled"


@runtime_checkable
class TenantLister(Protocol):
    """System-loop tenant enumeration. Routes use the operator-scoped lists."""

    async def list_all(self) -> list[Tenant]:
        """Every tenant, in tenant_id order."""
        ...


@runtime_checkable
class DatasourceLister(Protocol):
    """Tenant datasource definitions for enrollment filtering."""

    async def list_for_tenant(self, tenant_id: str) -> list[TenantDatasource]:
        """All definitions for one tenant."""
        ...

    async def get(self, tenant_id: str, datasource_id: str) -> TenantDatasource | None:
        """One definition, or None when never defined."""
        ...


@runtime_checkable
class DatasourceVerifier(Protocol):
    """Verified-flag writes. The poller clears the flag on confirmed auth-death."""

    async def set_verified(
        self, tenant_id: str, datasource_id: str, verified: bool
    ) -> TenantDatasource | None:
        """Flip verified after auth proof or auth death. None when never defined."""
        ...


@runtime_checkable
class SnapshotDualWriter(Protocol):
    """Snapshot reads plus the single-transaction sample/window write."""

    async def aget(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Return the stored snapshot, or None when absent."""
        ...

    async def aput_with_samples(
        self, snapshot: StoredCatalog, samples: list[TableSample]
    ) -> StoredCatalog:
        """Dual-write one poll tick: samples plus folded windows, one commit."""
        ...


@runtime_checkable
class StatsJanitor(Protocol):
    """Raw-sample retention deletes."""

    async def delete_older_than(self, tenant_id: str, cutoff: datetime) -> int:
        """Delete one tenant's samples older than the cutoff."""
        ...


@runtime_checkable
class ConfigJanitor(Protocol):
    """Expired config-snapshot retention deletes."""

    async def adelete_expired(self, tenant_id: str, before: datetime) -> int:
        """Delete one tenant's expired snapshots. Returns rows removed."""
        ...


@dataclass
class PollerDeps:
    """Everything one tick needs. Stores, never sessions: the tick owns commits."""

    tenants: TenantLister
    datasources: DatasourceLister
    credentials: CredentialStorePort
    snapshots: SnapshotDualWriter
    stats: StatsJanitor
    signals: SignalsPublisher
    verifier: DatasourceVerifier
    runtime_config: RuntimeConfig = field(default_factory=RuntimeConfig)
    retention_days: int = 90
    configs: ConfigJanitor | None = None


def _fold_tick(
    snapshot: StoredCatalog, reflected: list[ReflectedTable], now: datetime
) -> tuple[StoredCatalog, list[TableSample]]:
    """Fold one tick's reads plus stage the raw audit samples.

    The fold itself is shared with inline refresh; the samples list is the
    poller's audit grain and travels with the dual-write.
    """
    updated = fold_counts_into_snapshot(snapshot, reflected, now)
    keys = {
        qualified_key(table.schema_name or None, table.table_ref.table_name)
        for table in snapshot.tables
    }
    samples: list[TableSample] = []
    for table in reflected:
        key = qualified_key(table.schema_name or None, table.name)
        if key not in keys or table.row_count is None:
            continue
        schema_name, _, table_name = key.rpartition(".")
        if "." not in key:
            schema_name, table_name = "", key
        samples.append(
            TableSample(
                tenant_id=snapshot.tenant_id,
                datasource_id=snapshot.datasource_id,
                schema_name=schema_name,
                table_name=table_name,
                taken_at=now,
                row_count=table.row_count,
                source="slice" if table.partitions else "count",
                duration_ms=None,
            )
        )
    return updated, samples


async def _clear_verified_on_auth_death(
    deps: PollerDeps, target: PollTarget, now: datetime
) -> None:
    """Un-verify on confirmed auth-death. Timeouts and faults never reach here.

    The closed classifier is map_db_error: only AuthFailedError lands on this
    path. Flag first (source of truth), signals second (read-model lag heals
    on the next tick); either write failing logs loud and the decision stays
    failed:auth either way.
    """
    logger.warning(
        "poll target auth death tenant_id=%s datasource_id=%s",
        target.tenant_id,
        target.datasource_id,
    )
    try:
        await deps.verifier.set_verified(target.tenant_id, target.datasource_id, False)
    except Exception:
        logger.exception(
            "poll unverified flip failed tenant_id=%s datasource_id=%s",
            target.tenant_id,
            target.datasource_id,
        )
    try:
        await deps.signals.amark_verified(target.tenant_id, target.datasource_id, False, now)
    except Exception:
        logger.exception(
            "poll signals unmark failed tenant_id=%s datasource_id=%s",
            target.tenant_id,
            target.datasource_id,
        )


async def _collect_targets(deps: PollerDeps) -> list[PollTarget]:
    """Enroll verified, non-opted-out datasources with a resolvable secret."""
    targets: list[PollTarget] = []
    for tenant in await deps.tenants.list_all():
        for entry in await deps.datasources.list_for_tenant(tenant.tenant_id):
            target = await _to_target(deps, entry)
            if target is not None:
                targets.append(target)
    return targets


async def _to_target(deps: PollerDeps, entry: TenantDatasource) -> PollTarget | None:
    """One datasource to a poll target. None when an enrollment rule excludes it."""
    if not entry.verified:
        return None
    if entry.stats_polling_disabled:
        return None
    if not entry.credential:
        logger.warning(
            "poll target missing credential tenant_id=%s datasource_id=%s",
            entry.tenant_id,
            entry.datasource_id,
        )
        return None
    plaintext = await deps.credentials.fetch_plaintext(entry.tenant_id, entry.credential)
    if plaintext is None:
        logger.warning(
            "poll target unknown credential tenant_id=%s datasource_id=%s",
            entry.tenant_id,
            entry.datasource_id,
        )
        return None
    resolved = resolve_dsn(entry, plaintext)
    if resolved is None:
        logger.warning(
            "poll target unbuildable DSN tenant_id=%s datasource_id=%s",
            entry.tenant_id,
            entry.datasource_id,
        )
        return None
    return PollTarget(
        tenant_id=entry.tenant_id,
        datasource_id=entry.datasource_id,
        source=DatasourceRef(
            datasource_id=entry.datasource_id,
            dialect=DatabaseDialect(entry.dialect),
            dsn=SecretStr(resolved.decode("utf-8", errors="replace")),
        ),
    )


@traced("operator.poller.sample_target")
@timed("operator.poller.sample_target")
async def sample_target(deps: PollerDeps, target: PollTarget, now: datetime) -> PollTargetResult:
    """Sample one target: skip rules, then guarded reads plus the dual-write."""
    logger.debug(
        "poll target sampling tenant_id=%s datasource_id=%s",
        target.tenant_id,
        target.datasource_id,
    )
    run = sweep_summary_for(target.tenant_id, target.datasource_id)
    snapshot = await deps.snapshots.aget(target.tenant_id, target.datasource_id)
    entry = await deps.datasources.get(target.tenant_id, target.datasource_id)
    if entry is None:
        logger.debug(
            "poll target skipped tenant_id=%s datasource_id=%s decision=%s",
            target.tenant_id,
            target.datasource_id,
            f"skipped:{_SKIP_DELETED}",
        )
        return PollTargetResult(
            tenant_id=target.tenant_id,
            datasource_id=target.datasource_id,
            decision=f"skipped:{_SKIP_DELETED}",
        )
    decision = plan_poll(
        disabled=entry.stats_polling_disabled,
        sweep_running=run is not None and run.state == "running",
        snapshot_present=snapshot is not None,
        oracle=target.source.dialect is DatabaseDialect.ORACLE,
        postgres=target.source.dialect is DatabaseDialect.POSTGRESQL,
    )
    if decision != "sampled" or snapshot is None:
        logger.debug(
            "poll target skipped tenant_id=%s datasource_id=%s decision=%s",
            target.tenant_id,
            target.datasource_id,
            decision,
        )
        return PollTargetResult(
            tenant_id=target.tenant_id, datasource_id=target.datasource_id, decision=decision
        )
    keys = countable_keys(snapshot)
    if not keys:
        return PollTargetResult(
            tenant_id=target.tenant_id, datasource_id=target.datasource_id, decision=decision
        )
    try:
        if target.source.dialect is DatabaseDialect.POSTGRESQL:
            from inquest.runtime.db import reflect_postgres_counts

            reflected = await reflect_postgres_counts(
                target.source,
                keys,
                count_timeout_s=deps.runtime_config.count_timeout_s,
                count_budget_s=deps.runtime_config.count_budget_s,
            )
        else:
            reflected = await run_blocking(
                reflect_oracle_sync,
                target.source,
                keys,
                count_timeout_s=deps.runtime_config.count_timeout_s,
                count_budget_s=deps.runtime_config.count_budget_s,
                partition_slice_limit=deps.runtime_config.count_partition_slices,
            )
    except Exception as exc:
        mapped = map_db_error(exc, target.source.datasource_id)
        if isinstance(mapped, AuthFailedError):
            await _clear_verified_on_auth_death(deps, target, now)
            return PollTargetResult(
                tenant_id=target.tenant_id,
                datasource_id=target.datasource_id,
                decision="failed:auth",
            )
        logger.exception(
            "poll target failed tenant_id=%s datasource_id=%s",
            target.tenant_id,
            target.datasource_id,
        )
        return PollTargetResult(
            tenant_id=target.tenant_id,
            datasource_id=target.datasource_id,
            decision="failed:reflect",
        )
    updated, samples = _fold_tick(snapshot, reflected, now)
    await deps.snapshots.aput_with_samples(updated, samples)
    try:
        await deps.signals.amark_verified(target.tenant_id, target.datasource_id, True, now)
    except Exception:
        logger.exception(
            "poll signals stamp failed tenant_id=%s datasource_id=%s",
            target.tenant_id,
            target.datasource_id,
        )
    logger.info(
        "poll target sampled tenant_id=%s datasource_id=%s samples=%d",
        target.tenant_id,
        target.datasource_id,
        len(samples),
    )
    return PollTargetResult(
        tenant_id=target.tenant_id,
        datasource_id=target.datasource_id,
        decision=decision,
        samples=len(samples),
    )


async def _reconcile_signals(deps: PollerDeps, tenant_id: str) -> int:
    """Drop signals rows for targets that are no longer enrolled.

    A deleted, unverified, or opted-out datasource keeps no signal: absence
    reads unverified, so a lingering row would contradict the definition.
    Credential-missing targets keep their row — a transient secret outage
    must not read as unverified.
    """
    definitions = {
        entry.datasource_id: entry for entry in await deps.datasources.list_for_tenant(tenant_id)
    }
    removed = 0
    for datasource_id in await deps.signals.alist_sources(tenant_id):
        entry = definitions.get(datasource_id)
        if entry is None or not entry.verified or entry.stats_polling_disabled:
            if await deps.signals.adelete(tenant_id, datasource_id):
                removed += 1
    if removed:
        logger.info("poll signals reconciled tenant_id=%s removed=%d", tenant_id, removed)
    return removed


@traced("operator.poller.run_tick")
@timed("operator.poller.run_tick")
async def run_poll_tick(deps: PollerDeps, now: datetime | None = None) -> PollTickReport:
    """Run one tick across every enrolled target. One target's failure never stops the rest."""
    logger.debug("poll tick starting")
    at = now or datetime.now(UTC)
    results: list[PollTargetResult] = []
    for target in await _collect_targets(deps):
        try:
            results.append(await sample_target(deps, target, at))
        except Exception:
            logger.exception(
                "poll target failed tenant_id=%s datasource_id=%s",
                target.tenant_id,
                target.datasource_id,
            )
            results.append(
                PollTargetResult(
                    tenant_id=target.tenant_id,
                    datasource_id=target.datasource_id,
                    decision="failed:tick",
                )
            )
    cutoff = at - timedelta(days=deps.retention_days)
    for tenant in await deps.tenants.list_all():
        try:
            await deps.stats.delete_older_than(tenant.tenant_id, cutoff)
        except Exception:
            logger.exception(
                "poll janitor failed tenant_id=%s",
                tenant.tenant_id,
            )
        if deps.configs is not None:
            try:
                await deps.configs.adelete_expired(tenant.tenant_id, at)
            except Exception:
                logger.exception(
                    "poll config janitor failed tenant_id=%s",
                    tenant.tenant_id,
                )
        try:
            await _reconcile_signals(deps, tenant.tenant_id)
        except Exception:
            logger.exception(
                "poll signals reconcile failed tenant_id=%s",
                tenant.tenant_id,
            )
    logger.info("poll tick finished targets=%d", len(results))
    return PollTickReport(at=at, targets=tuple(results))


async def poller_loop(deps: PollerDeps, tick_s: float) -> None:
    """Forever loop for the serve lifespan. Cancellation stops the loop."""
    while True:
        try:
            await run_poll_tick(deps)
        except Exception:
            logger.exception("poll tick failed")
        await asyncio.sleep(tick_s)


__all__ = [
    "PollTarget",
    "PollTargetResult",
    "PollTickReport",
    "PollerDeps",
    "plan_poll",
    "poller_loop",
    "run_poll_tick",
    "sample_target",
]
