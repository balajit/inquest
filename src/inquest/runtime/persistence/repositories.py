"""Catalog snapshot repository. Thin row mapper over a checked-out session.

Translation only: grant checks, reflection, and fingerprinting live in the
service. The repository takes its session, owns no engines, and never commits:
callers own commit or rollback. SQLite returns naive datetimes, so reads
reattach UTC.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from inquest.code_intel.model import TableRef, TableSchema
from inquest.code_intel.resources import ConfigEntry
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.runtime.config_store import StoredConfigSnapshot
from inquest.runtime.db import (
    DatabaseDialect,
    FailureStage,
    StoredCatalog,
    TableFailure,
    TableOutcome,
    TableSample,
    TableWindowFold,
)
from inquest.runtime.diagnostics import PlanReason
from inquest.runtime.persistence.models import (
    ConfigSnapshotRow,
    DatasourceCatalogRow,
    DatasourceSignalsRow,
    DatasourceTableFailureRow,
    DatasourceTableStatRow,
    DiagnosticQueryRow,
)
from inquest.runtime.querybank import BANK_HARD_CAP, QueryBankFullError, SavedQuery

logger = get_logger(__name__)


def _utc(value: datetime | None) -> datetime | None:
    """Attach UTC to naive SQLite timestamps. Postgres values pass through."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _to_domain(row: DatasourceCatalogRow) -> StoredCatalog:
    """Translate one row. Corrupt enums fail closed rather than guessing."""
    reflected = _utc(row.reflected_at)
    checked = _utc(row.checked_at)
    assert reflected is not None and checked is not None
    return StoredCatalog(
        tenant_id=row.tenant_id,
        datasource_id=row.datasource_id,
        dialect=DatabaseDialect(row.dialect),
        fingerprint=row.fingerprint,
        tables=tuple(TableSchema.model_validate(document) for document in row.snapshot),
        counts=dict(row.counts) if row.counts is not None else {},
        counts_at=_utc(row.counts_at),
        outcomes=(
            {key: TableOutcome(value) for key, value in row.outcomes.items()}
            if row.outcomes is not None
            else {}
        ),
        trend_outcomes=(
            {key: TableOutcome(value) for key, value in row.trend_outcomes.items()}
            if row.trend_outcomes is not None
            else {}
        ),
        missing_fk_targets=(
            tuple(row.missing_fk_targets) if row.missing_fk_targets is not None else ()
        ),
        windows=(
            {key: TableWindowFold.model_validate(document) for key, document in row.windows.items()}
            if row.windows is not None
            else {}
        ),
        reflected_at=reflected,
        checked_at=checked,
    )


class CatalogSnapshotRepository:
    """Catalog snapshot rows keyed by (tenant_id, datasource_id)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @traced("runtime.db.snapshot.put")
    @timed("runtime.db.snapshot.put")
    async def put(self, snapshot: StoredCatalog) -> StoredCatalog:
        """Upsert by key. Returns the snapshot as stored."""
        row = await self._row(snapshot.tenant_id, snapshot.datasource_id)
        payload = [table.model_dump(mode="json") for table in snapshot.tables]
        outcomes = {key: outcome.value for key, outcome in snapshot.outcomes.items()}
        trends = {key: trend.value for key, trend in snapshot.trend_outcomes.items()}
        missing = list(snapshot.missing_fk_targets)
        windows = {key: fold.model_dump(mode="json") for key, fold in snapshot.windows.items()}
        if row is None:
            self._session.add(
                DatasourceCatalogRow(
                    tenant_id=snapshot.tenant_id,
                    datasource_id=snapshot.datasource_id,
                    dialect=snapshot.dialect.value,
                    fingerprint=snapshot.fingerprint,
                    snapshot=payload,
                    counts=dict(snapshot.counts),
                    counts_at=snapshot.counts_at,
                    outcomes=outcomes,
                    trend_outcomes=trends,
                    missing_fk_targets=missing,
                    windows=windows,
                    reflected_at=snapshot.reflected_at,
                    checked_at=snapshot.checked_at,
                )
            )
        else:
            row.dialect = snapshot.dialect.value
            row.fingerprint = snapshot.fingerprint
            row.snapshot = payload
            row.counts = dict(snapshot.counts)
            row.counts_at = snapshot.counts_at
            row.outcomes = outcomes
            row.trend_outcomes = trends
            row.missing_fk_targets = missing
            row.windows = windows
            row.reflected_at = snapshot.reflected_at
            row.checked_at = snapshot.checked_at
        await self._session.flush()
        logger.debug(
            "catalog row stored tenant_id=%s datasource_id=%s tables=%d",
            snapshot.tenant_id,
            snapshot.datasource_id,
            len(snapshot.tables),
        )
        return snapshot

    @traced("runtime.db.snapshot.get")
    @timed("runtime.db.snapshot.get")
    async def get(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Return the stored snapshot, or None when absent."""
        row = await self._row(tenant_id, datasource_id)
        if row is None:
            logger.debug(
                "catalog row read tenant_id=%s datasource_id=%s found=False",
                tenant_id,
                datasource_id,
            )
            return None
        logger.debug(
            "catalog row read tenant_id=%s datasource_id=%s found=True",
            tenant_id,
            datasource_id,
        )
        return _to_domain(row)

    @traced("runtime.db.snapshot.touch")
    @timed("runtime.db.snapshot.touch")
    async def touch(self, tenant_id: str, datasource_id: str, at: datetime) -> None:
        """Mark a rescan that left the snapshot unchanged."""
        row = await self._row(tenant_id, datasource_id)
        if row is None:
            return
        row.checked_at = at
        await self._session.flush()
        logger.debug("catalog row touched tenant_id=%s datasource_id=%s", tenant_id, datasource_id)

    async def _row(self, tenant_id: str, datasource_id: str) -> DatasourceCatalogRow | None:
        return (
            await self._session.execute(
                select(DatasourceCatalogRow).where(
                    DatasourceCatalogRow.tenant_id == tenant_id,
                    DatasourceCatalogRow.datasource_id == datasource_id,
                )
            )
        ).scalar_one_or_none()

    @traced("runtime.db.snapshot.delete")
    @timed("runtime.db.snapshot.delete")
    async def delete(self, tenant_id: str, datasource_id: str) -> bool:
        """Remove one snapshot. False when absent; idempotent. Flush only."""
        row = await self._row(tenant_id, datasource_id)
        if row is None:
            return False
        await self._session.delete(row)
        await self._session.flush()
        logger.debug(
            "catalog row deleted tenant_id=%s datasource_id=%s",
            tenant_id,
            datasource_id,
        )
        return True


class TableStatsRepository:
    """Raw poll samples keyed by (tenant, datasource, schema, table, taken_at)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @traced("runtime.db.stats.put_samples")
    @timed("runtime.db.stats.put_samples")
    async def put_samples(self, samples: list[TableSample]) -> int:
        """Insert one tick's samples. Caller owns commit; flush only."""
        for sample in samples:
            self._session.add(
                DatasourceTableStatRow(
                    tenant_id=sample.tenant_id,
                    datasource_id=sample.datasource_id,
                    schema_name=sample.schema_name,
                    table_name=sample.table_name,
                    taken_at=sample.taken_at,
                    row_count=sample.row_count,
                    source=sample.source,
                    duration_ms=sample.duration_ms,
                )
            )
        await self._session.flush()
        logger.debug(
            "stats samples staged tenant_id=%s datasource_id=%s samples=%d",
            samples[0].tenant_id if samples else "",
            samples[0].datasource_id if samples else "",
            len(samples),
        )
        return len(samples)

    @traced("runtime.db.stats.delete_older_than")
    @timed("runtime.db.stats.delete_older_than")
    async def delete_older_than(self, tenant_id: str, cutoff: datetime) -> int:
        """Janitor delete for one tenant's samples older than the cutoff.

        One statement, no row materialization: retention cost stays flat no
        matter how long the janitor has been away.
        """
        result = await self._session.execute(
            delete(DatasourceTableStatRow).where(
                DatasourceTableStatRow.tenant_id == tenant_id,
                DatasourceTableStatRow.taken_at < cutoff,
            )
        )
        await self._session.flush()
        # Rowcount rides the sync cursor; the async Result type hides it.
        removed = int(getattr(result, "rowcount", 0) or 0)
        logger.info("stats janitor deleted tenant_id=%s rows=%d", tenant_id, removed)
        return removed

    @traced("runtime.db.stats.delete_for_source")
    @timed("runtime.db.stats.delete_for_source")
    async def delete_for_source(self, tenant_id: str, datasource_id: str) -> int:
        """Delete every sample for one datasource. One statement, no row materialization."""
        result = await self._session.execute(
            delete(DatasourceTableStatRow).where(
                DatasourceTableStatRow.tenant_id == tenant_id,
                DatasourceTableStatRow.datasource_id == datasource_id,
            )
        )
        await self._session.flush()
        removed = int(getattr(result, "rowcount", 0) or 0)
        logger.debug(
            "stats source deleted tenant_id=%s datasource_id=%s rows=%d",
            tenant_id,
            datasource_id,
            removed,
        )
        return removed


class DatasourceSignalsRepository:
    """Live liveness rows keyed by (tenant_id, datasource_id)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @traced("runtime.db.signals.get")
    @timed("runtime.db.signals.get")
    async def get(self, tenant_id: str, datasource_id: str) -> tuple[bool, datetime | None]:
        """Return (verified, verified_at). Absent row reads unverified, never an error."""
        row = await self._row(tenant_id, datasource_id)
        if row is None:
            logger.debug(
                "signals row read tenant_id=%s datasource_id=%s found=False",
                tenant_id,
                datasource_id,
            )
            return False, None
        logger.debug(
            "signals row read tenant_id=%s datasource_id=%s found=True verified=%s",
            tenant_id,
            datasource_id,
            row.verified,
        )
        return bool(row.verified), _utc(row.verified_at)

    @traced("runtime.db.signals.mark")
    @timed("runtime.db.signals.mark")
    async def mark_verified(
        self, tenant_id: str, datasource_id: str, verified: bool, at: datetime
    ) -> None:
        """Upsert one signal. Caller owns commit; flush only."""
        row = await self._row(tenant_id, datasource_id)
        if row is None:
            self._session.add(
                DatasourceSignalsRow(
                    tenant_id=tenant_id,
                    datasource_id=datasource_id,
                    verified=verified,
                    verified_at=at if verified else None,
                )
            )
        else:
            row.verified = verified
            row.verified_at = at if verified else None
        await self._session.flush()
        logger.debug(
            "signals row marked tenant_id=%s datasource_id=%s verified=%s",
            tenant_id,
            datasource_id,
            verified,
        )

    @traced("runtime.db.signals.list_sources")
    @timed("runtime.db.signals.list_sources")
    async def list_sources(self, tenant_id: str) -> tuple[str, ...]:
        """Every datasource_id with a signals row for one tenant, in id order."""
        rows = (
            await self._session.execute(
                select(DatasourceSignalsRow.datasource_id)
                .where(DatasourceSignalsRow.tenant_id == tenant_id)
                .order_by(DatasourceSignalsRow.datasource_id.asc())
            )
        ).scalars()
        return tuple(rows)

    @traced("runtime.db.signals.delete")
    @timed("runtime.db.signals.delete")
    async def delete(self, tenant_id: str, datasource_id: str) -> bool:
        """Remove one signal. False when absent; idempotent. Flush only."""
        row = await self._row(tenant_id, datasource_id)
        if row is None:
            return False
        await self._session.delete(row)
        await self._session.flush()
        logger.debug(
            "signals row deleted tenant_id=%s datasource_id=%s",
            tenant_id,
            datasource_id,
        )
        return True

    async def _row(self, tenant_id: str, datasource_id: str) -> DatasourceSignalsRow | None:
        return (
            await self._session.execute(
                select(DatasourceSignalsRow).where(
                    DatasourceSignalsRow.tenant_id == tenant_id,
                    DatasourceSignalsRow.datasource_id == datasource_id,
                )
            )
        ).scalar_one_or_none()


def _query_to_domain(row: DiagnosticQueryRow) -> SavedQuery:
    """Translate one bank row. Corrupt enums fail closed rather than guessing."""
    tables = tuple(
        TableRef.model_validate(document) for document in row.tables if isinstance(document, dict)
    )
    created = row.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    executed = row.last_executed_at
    if executed is not None and executed.tzinfo is None:
        executed = executed.replace(tzinfo=UTC)
    return SavedQuery(
        id=row.query_id,
        tenant_id=row.tenant_id,
        template=row.template,
        tables=tables,
        dialect=DatabaseDialect(row.dialect),
        reason=PlanReason(row.reason),
        created=created,
        execution_count=row.execution_count,
        catalog_hash=row.catalog_hash,
        last_executed_at=executed,
    )


class QueryBankRepository:
    """Diagnostic query bank rows keyed by (tenant_id, query_id)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @traced("runtime.db.bank.put")
    @timed("runtime.db.bank.put")
    async def put(self, entry: SavedQuery) -> SavedQuery:
        """Upsert by key. Existing ids return stored (counters preserved)."""
        row = await self._row(entry.tenant_id, entry.id)
        if row is None:
            existing = await self._count(entry.tenant_id)
            if existing >= BANK_HARD_CAP:
                raise QueryBankFullError(entry.tenant_id)
            self._session.add(
                DiagnosticQueryRow(
                    tenant_id=entry.tenant_id,
                    query_id=entry.id,
                    template=entry.template,
                    tables=[table.model_dump(mode="json") for table in entry.tables],
                    dialect=entry.dialect.value,
                    reason=entry.reason.value,
                    execution_count=entry.execution_count,
                    catalog_hash=entry.catalog_hash,
                    last_executed_at=entry.last_executed_at,
                )
            )
        else:
            row.template = entry.template
            row.tables = [table.model_dump(mode="json") for table in entry.tables]
            row.dialect = entry.dialect.value
            row.reason = entry.reason.value
            row.catalog_hash = entry.catalog_hash
        await self._session.flush()
        logger.debug(
            "query bank stored tenant_id=%s query_id=%s",
            entry.tenant_id,
            entry.id[:12],
        )
        stored = await self._row(entry.tenant_id, entry.id)
        assert stored is not None
        return _query_to_domain(stored)

    @traced("runtime.db.bank.record")
    @timed("runtime.db.bank.record")
    async def record(
        self, tenant_id: str, query_id: str, at: datetime, catalog_hash: str
    ) -> SavedQuery | None:
        """Atomic increment plus stamp. None when the template is absent."""
        row = await self._row(tenant_id, query_id)
        if row is None:
            return None
        row.execution_count = row.execution_count + 1
        row.last_executed_at = at
        row.catalog_hash = catalog_hash
        await self._session.flush()
        return _query_to_domain(row)

    @traced("runtime.db.bank.get")
    @timed("runtime.db.bank.get")
    async def get(self, tenant_id: str, query_id: str) -> SavedQuery | None:
        """Return one template, or None when absent."""
        row = await self._row(tenant_id, query_id)
        return _query_to_domain(row) if row is not None else None

    @traced("runtime.db.bank.list")
    @timed("runtime.db.bank.list")
    async def list(self, tenant_id: str, limit: int = 100) -> list[SavedQuery]:
        """Hottest first: execution count desc, created asc."""
        rows = (
            await self._session.execute(
                select(DiagnosticQueryRow)
                .where(DiagnosticQueryRow.tenant_id == tenant_id)
                .order_by(
                    DiagnosticQueryRow.execution_count.desc(),
                    DiagnosticQueryRow.created_at.asc(),
                )
                .limit(max(1, limit))
            )
        ).scalars()
        return [_query_to_domain(row) for row in rows]

    async def _count(self, tenant_id: str) -> int:
        from sqlalchemy import func as _func

        return int(
            (
                await self._session.execute(
                    select(_func.count()).where(DiagnosticQueryRow.tenant_id == tenant_id)
                )
            ).scalar_one()
        )

    async def _row(self, tenant_id: str, query_id: str) -> DiagnosticQueryRow | None:
        return (
            await self._session.execute(
                select(DiagnosticQueryRow).where(
                    DiagnosticQueryRow.tenant_id == tenant_id,
                    DiagnosticQueryRow.query_id == query_id,
                )
            )
        ).scalar_one_or_none()


def _failure_to_domain(row: DatasourceTableFailureRow) -> TableFailure:
    """Translate one ledger row. Corrupt enums fail closed rather than guessing."""
    return TableFailure(
        tenant_id=row.tenant_id,
        datasource_id=row.datasource_id,
        qualified_key=row.qualified_key,
        stage=FailureStage(row.stage),
        outcome=TableOutcome(row.outcome),
        reason=row.reason,
        attempts=row.attempts,
        first_run_id=row.first_run_id,
        last_run_id=row.last_run_id,
    )


class TableFailureRepository:
    """Failure ledger rows keyed by (tenant_id, datasource_id, qualified_key)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @traced("runtime.db.failures.record")
    @timed("runtime.db.failures.record")
    async def record_batch(self, failures: tuple[TableFailure, ...]) -> int:
        """Upsert one batch, latest-wins with attempt history. Returns rows written."""
        for failure in failures:
            row = (
                await self._session.execute(
                    select(DatasourceTableFailureRow).where(
                        DatasourceTableFailureRow.tenant_id == failure.tenant_id,
                        DatasourceTableFailureRow.datasource_id == failure.datasource_id,
                        DatasourceTableFailureRow.qualified_key == failure.qualified_key,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                self._session.add(
                    DatasourceTableFailureRow(
                        tenant_id=failure.tenant_id,
                        datasource_id=failure.datasource_id,
                        qualified_key=failure.qualified_key,
                        stage=failure.stage.value,
                        outcome=failure.outcome.value,
                        reason=failure.reason,
                        attempts=failure.attempts,
                        first_run_id=failure.first_run_id,
                        last_run_id=failure.last_run_id,
                    )
                )
            else:
                if row.last_run_id != failure.last_run_id:
                    row.attempts = row.attempts + 1
                row.stage = failure.stage.value
                row.outcome = failure.outcome.value
                row.reason = failure.reason
                row.last_run_id = failure.last_run_id
        await self._session.flush()
        logger.debug(
            "failure rows recorded failures=%d",
            len(failures),
        )
        return len(failures)

    @traced("runtime.db.failures.resolve")
    @timed("runtime.db.failures.resolve")
    async def resolve_keys(self, tenant_id: str, datasource_id: str, keys: tuple[str, ...]) -> int:
        """Delete resolved keys. Returns rows resolved."""
        if not keys:
            return 0
        rows = (
            await self._session.execute(
                select(DatasourceTableFailureRow).where(
                    DatasourceTableFailureRow.tenant_id == tenant_id,
                    DatasourceTableFailureRow.datasource_id == datasource_id,
                    DatasourceTableFailureRow.qualified_key.in_(keys),
                )
            )
        ).scalars()
        resolved = 0
        for row in rows:
            await self._session.delete(row)
            resolved += 1
        await self._session.flush()
        logger.debug(
            "failure rows resolved tenant_id=%s datasource_id=%s resolved=%d",
            tenant_id,
            datasource_id,
            resolved,
        )
        return resolved

    @traced("runtime.db.failures.unresolved")
    @timed("runtime.db.failures.unresolved")
    async def unresolved_for(self, tenant_id: str, datasource_id: str) -> tuple[TableFailure, ...]:
        """Retry set, ordered by key."""
        rows = (
            await self._session.execute(
                select(DatasourceTableFailureRow)
                .where(
                    DatasourceTableFailureRow.tenant_id == tenant_id,
                    DatasourceTableFailureRow.datasource_id == datasource_id,
                )
                .order_by(DatasourceTableFailureRow.qualified_key.asc())
            )
        ).scalars()
        return tuple(_failure_to_domain(row) for row in rows)

    @traced("runtime.db.failures.counts")
    @timed("runtime.db.failures.counts")
    async def counts_for(self, tenant_id: str, datasource_id: str) -> dict[str, int]:
        """Unresolved counts keyed by 'stage:outcome'."""
        counts: dict[str, int] = {}
        for failure in await self.unresolved_for(tenant_id, datasource_id):
            key = f"{failure.stage.value}:{failure.outcome.value}"
            counts[key] = counts.get(key, 0) + 1
        return counts


def _config_to_domain(row: ConfigSnapshotRow) -> StoredConfigSnapshot:
    """Translate one row. Corrupt entries fail closed rather than guessing."""
    captured = _utc(row.captured_at)
    checked = _utc(row.checked_at)
    assert captured is not None and checked is not None
    return StoredConfigSnapshot(
        tenant_id=row.tenant_id,
        scope=row.scope,
        fingerprint=row.fingerprint,
        entries=tuple(ConfigEntry.model_validate(document) for document in row.payload),
        entry_count=row.entry_count,
        digests=dict(row.digests),
        is_golden=row.is_golden,
        captured_at=captured,
        expires_at=_utc(row.expires_at),
        checked_at=checked,
    )


class ConfigSnapshotRepository:
    """Config snapshot rows keyed by (tenant_id, scope, fingerprint)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @traced("runtime.config.snapshot.put_or_touch")
    @timed("runtime.config.snapshot.put_or_touch")
    async def put_or_touch(self, snapshot: StoredConfigSnapshot) -> StoredConfigSnapshot:
        """Insert a new fingerprint; touch checked_at when it already exists.

        Resubmissions never duplicate: the second capture of identical
        documents extends the row instead of adding one.
        """
        existing = await self._row(snapshot.tenant_id, snapshot.scope, snapshot.fingerprint)
        if existing is not None:
            existing.checked_at = snapshot.checked_at
            existing.expires_at = snapshot.expires_at
            await self._session.flush()
            logger.debug(
                "config row touched tenant_id=%s scope=%s fingerprint=%s",
                snapshot.tenant_id,
                snapshot.scope,
                snapshot.fingerprint[:12],
            )
            return _config_to_domain(existing)
        self._session.add(
            ConfigSnapshotRow(
                tenant_id=snapshot.tenant_id,
                scope=snapshot.scope,
                fingerprint=snapshot.fingerprint,
                payload=[entry.model_dump(mode="json") for entry in snapshot.entries],
                entry_count=snapshot.entry_count,
                digests=dict(snapshot.digests),
                is_golden=snapshot.is_golden,
                captured_at=snapshot.captured_at,
                expires_at=snapshot.expires_at,
                checked_at=snapshot.checked_at,
            )
        )
        await self._session.flush()
        logger.debug(
            "config row stored tenant_id=%s scope=%s entries=%d",
            snapshot.tenant_id,
            snapshot.scope,
            snapshot.entry_count,
        )
        return snapshot

    @traced("runtime.config.snapshot.get")
    @timed("runtime.config.snapshot.get")
    async def get(
        self, tenant_id: str, scope: str, fingerprint: str | None = None
    ) -> StoredConfigSnapshot | None:
        """Golden pin when set, else newest; exact fingerprint when given."""
        if fingerprint is not None:
            row = await self._row(tenant_id, scope, fingerprint)
            logger.debug(
                "config row read tenant_id=%s scope=%s found=%s",
                tenant_id,
                scope,
                row is not None,
            )
            return _config_to_domain(row) if row is not None else None
        golden = (
            await self._session.execute(
                select(ConfigSnapshotRow).where(
                    ConfigSnapshotRow.tenant_id == tenant_id,
                    ConfigSnapshotRow.scope == scope,
                    ConfigSnapshotRow.is_golden.is_(True),
                )
            )
        ).scalar_one_or_none()
        if golden is not None:
            return _config_to_domain(golden)
        newest = (
            (
                await self._session.execute(
                    select(ConfigSnapshotRow)
                    .where(
                        ConfigSnapshotRow.tenant_id == tenant_id,
                        ConfigSnapshotRow.scope == scope,
                    )
                    .order_by(ConfigSnapshotRow.captured_at.desc())
                )
            )
            .scalars()
            .first()
        )
        logger.debug(
            "config row read tenant_id=%s scope=%s found=%s",
            tenant_id,
            scope,
            newest is not None,
        )
        return _config_to_domain(newest) if newest is not None else None

    @traced("runtime.config.snapshot.promote")
    @timed("runtime.config.snapshot.promote")
    async def promote(self, tenant_id: str, scope: str, fingerprint: str) -> bool:
        """Pin one fingerprint golden, clearing the scope's old pin. False when absent."""
        row = await self._row(tenant_id, scope, fingerprint)
        if row is None:
            return False
        await self._session.execute(
            update(ConfigSnapshotRow)
            .where(
                ConfigSnapshotRow.tenant_id == tenant_id,
                ConfigSnapshotRow.scope == scope,
                ConfigSnapshotRow.is_golden.is_(True),
            )
            .values(is_golden=False)
        )
        row.is_golden = True
        await self._session.flush()
        logger.debug(
            "config row promoted tenant_id=%s scope=%s fingerprint=%s",
            tenant_id,
            scope,
            fingerprint[:12],
        )
        return True

    @traced("runtime.config.snapshot.delete_expired")
    @timed("runtime.config.snapshot.delete_expired")
    async def delete_expired(self, tenant_id: str, before: datetime) -> int:
        """Janitor delete for one tenant's expired snapshots.

        One statement, no row materialization: retention cost stays flat no
        matter how long the janitor has been away.
        """
        result = await self._session.execute(
            delete(ConfigSnapshotRow).where(
                ConfigSnapshotRow.tenant_id == tenant_id,
                ConfigSnapshotRow.expires_at.is_not(None),
                ConfigSnapshotRow.expires_at < before,
            )
        )
        await self._session.flush()
        # Rowcount rides the sync cursor; the async Result type hides it.
        removed = int(getattr(result, "rowcount", 0) or 0)
        logger.info("config janitor deleted tenant_id=%s rows=%d", tenant_id, removed)
        return removed

    @traced("runtime.config.snapshot.count_scope")
    @timed("runtime.config.snapshot.count_scope")
    async def count_scope(self, tenant_id: str, scope: str) -> int:
        """Row count for one scope. Proves touch-does-not-duplicate."""
        rows = (
            await self._session.execute(
                select(ConfigSnapshotRow.id).where(
                    ConfigSnapshotRow.tenant_id == tenant_id,
                    ConfigSnapshotRow.scope == scope,
                )
            )
        ).all()
        return len(rows)

    async def _row(self, tenant_id: str, scope: str, fingerprint: str) -> ConfigSnapshotRow | None:
        return (
            await self._session.execute(
                select(ConfigSnapshotRow).where(
                    ConfigSnapshotRow.tenant_id == tenant_id,
                    ConfigSnapshotRow.scope == scope,
                    ConfigSnapshotRow.fingerprint == fingerprint,
                )
            )
        ).scalar_one_or_none()


__all__ = [
    "QueryBankRepository",
    "CatalogSnapshotRepository",
    "ConfigSnapshotRepository",
    "DatasourceSignalsRepository",
    "TableFailureRepository",
]
