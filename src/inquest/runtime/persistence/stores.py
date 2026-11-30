"""Database-backed catalog snapshot store. Sync signatures, async sessions.

One store method per snapshot-port operation. Each method opens one session on
the shared bridge loop — the same loop C11 stores use, so the process keeps a
single loop thread — runs the repository call, commits, and returns.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.exc import SQLAlchemyError as _SQLAlchemyError

from inquest.code_intel.resources import CodeConfigDocument
from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.persistence.bridge import run_await
from inquest.runtime.config_store import (
    ConfigDiff,
    ConfigSnapshotError,
    StoredConfigSnapshot,
    build_snapshot,
    diff_configs,
)
from inquest.runtime.db import StoredCatalog, TableFailure, TableSample
from inquest.runtime.persistence.repositories import (
    CatalogSnapshotRepository,
    ConfigSnapshotRepository,
    DatasourceSignalsRepository,
    QueryBankRepository,
    TableFailureRepository,
    TableStatsRepository,
)
from inquest.runtime.querybank import SavedQuery

logger = get_logger(__name__)

_SavedQueryList = list["SavedQuery"]


class DbCatalogStore:
    """CatalogSnapshotPort backed by the investigations database."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("runtime.store.catalog.get")
    @timed("runtime.store.catalog.get")
    def get(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Return the stored snapshot, or None when absent. Sync callers only."""
        return run_await(self._get(tenant_id, datasource_id))

    async def _get(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await CatalogSnapshotRepository(session).get(tenant_id, datasource_id)

    @traced("runtime.store.catalog.aget")
    @timed("runtime.store.catalog.aget")
    async def aget(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Async twin of get: same session on the caller's own loop, no bridge."""
        return await self._get(tenant_id, datasource_id)

    @traced("runtime.store.catalog.put")
    @timed("runtime.store.catalog.put")
    def put(self, snapshot: StoredCatalog) -> StoredCatalog:
        """Upsert one snapshot. Returns it as stored. Sync callers only."""
        stored = run_await(self._put(snapshot))
        logger.info(
            "catalog snapshot stored tenant_id=%s datasource_id=%s tables=%d",
            stored.tenant_id,
            stored.datasource_id,
            len(stored.tables),
        )
        return stored

    async def _put(self, snapshot: StoredCatalog) -> StoredCatalog:
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await CatalogSnapshotRepository(session).put(snapshot)
            await session.commit()
            return stored

    @traced("runtime.store.catalog.aput")
    @timed("runtime.store.catalog.aput")
    async def aput(self, snapshot: StoredCatalog) -> StoredCatalog:
        """Async twin of put: same write on the caller's own loop, no bridge."""
        stored = await self._put(snapshot)
        logger.info(
            "catalog snapshot stored tenant_id=%s datasource_id=%s tables=%d",
            stored.tenant_id,
            stored.datasource_id,
            len(stored.tables),
        )
        return stored

    @traced("runtime.store.catalog.touch")
    @timed("runtime.store.catalog.touch")
    def touch(self, tenant_id: str, datasource_id: str, at: datetime) -> None:
        """Mark a rescan that left the snapshot unchanged. Sync callers only."""
        run_await(self._touch(tenant_id, datasource_id, at))

    async def _touch(self, tenant_id: str, datasource_id: str, at: datetime) -> None:
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            await CatalogSnapshotRepository(session).touch(tenant_id, datasource_id, at)
            await session.commit()

    @traced("runtime.store.catalog.atouch")
    @timed("runtime.store.catalog.atouch")
    async def atouch(self, tenant_id: str, datasource_id: str, at: datetime) -> None:
        """Async twin of touch: same write on the caller's own loop, no bridge."""
        await self._touch(tenant_id, datasource_id, at)

    @traced("runtime.store.catalog.adelete")
    @timed("runtime.store.catalog.adelete")
    async def adelete(self, tenant_id: str, datasource_id: str) -> bool:
        """Remove one snapshot. False when absent; idempotent."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            removed = await CatalogSnapshotRepository(session).delete(tenant_id, datasource_id)
            await session.commit()
            return removed

    @traced("runtime.store.catalog.aput_with_samples")
    @timed("runtime.store.catalog.aput_with_samples")
    async def aput_with_samples(
        self, snapshot: StoredCatalog, samples: list[TableSample]
    ) -> StoredCatalog:
        """Dual-write one poll tick: raw samples plus folded windows, one commit.

        One session, one transaction: samples without windows (or windows
        without samples) never persist. Async-only; the poller is the sole
        caller and already runs on a loop.
        """
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            await TableStatsRepository(session).put_samples(samples)
            stored = await CatalogSnapshotRepository(session).put(snapshot)
            await session.commit()
        logger.info(
            "poll tick stored tenant_id=%s datasource_id=%s samples=%d tables=%d",
            stored.tenant_id,
            stored.datasource_id,
            len(samples),
            len(stored.tables),
        )
        return stored


class DbConfigSnapshotStore:
    """ConfigSnapshotPort backed by the investigations database."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("runtime.config.store.capture")
    @timed("runtime.config.store.capture")
    def capture(
        self,
        tenant_id: str,
        scope: str,
        documents: tuple[CodeConfigDocument, ...],
        *,
        taken_at: datetime | None = None,
    ) -> StoredConfigSnapshot:
        """Merge, redact, fingerprint, put-or-touch. Sync callers only."""
        stored = run_await(self._capture(tenant_id, scope, documents, taken_at=taken_at))
        logger.info(
            "config snapshot captured tenant_id=%s scope=%s fingerprint=%s entries=%d golden=%s",
            stored.tenant_id,
            stored.scope,
            stored.fingerprint[:12],
            stored.entry_count,
            stored.is_golden,
        )
        return stored

    async def _capture(
        self,
        tenant_id: str,
        scope: str,
        documents: tuple[CodeConfigDocument, ...],
        *,
        taken_at: datetime | None,
    ) -> StoredConfigSnapshot:
        snapshot = build_snapshot(tenant_id, scope, documents, taken_at)
        try:
            async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
                stored = await ConfigSnapshotRepository(session).put_or_touch(snapshot)
                await session.commit()
                return stored
        except _SQLAlchemyError as exc:
            raise ConfigSnapshotError(f"config capture failed: {exc}") from exc

    @traced("runtime.config.store.acapture")
    @timed("runtime.config.store.acapture")
    async def acapture(
        self,
        tenant_id: str,
        scope: str,
        documents: tuple[CodeConfigDocument, ...],
        *,
        taken_at: datetime | None = None,
    ) -> StoredConfigSnapshot:
        """Async twin of capture: same merge on the caller's own loop, no bridge."""
        stored = await self._capture(tenant_id, scope, documents, taken_at=taken_at)
        logger.info(
            "config snapshot captured tenant_id=%s scope=%s fingerprint=%s entries=%d golden=%s",
            stored.tenant_id,
            stored.scope,
            stored.fingerprint[:12],
            stored.entry_count,
            stored.is_golden,
        )
        return stored

    @traced("runtime.config.store.get")
    @timed("runtime.config.store.get")
    def get(
        self, tenant_id: str, scope: str, fingerprint: str | None = None
    ) -> StoredConfigSnapshot | None:
        """Golden pin when set, else newest; exact fingerprint when given."""
        return run_await(self._get(tenant_id, scope, fingerprint))

    async def _get(
        self, tenant_id: str, scope: str, fingerprint: str | None
    ) -> StoredConfigSnapshot | None:
        try:
            async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
                return await ConfigSnapshotRepository(session).get(tenant_id, scope, fingerprint)
        except _SQLAlchemyError as exc:
            raise ConfigSnapshotError(f"config snapshot read failed: {exc}") from exc

    @traced("runtime.config.store.aget")
    @timed("runtime.config.store.aget")
    async def aget(
        self, tenant_id: str, scope: str, fingerprint: str | None = None
    ) -> StoredConfigSnapshot | None:
        """Async twin of get, for callers already on a loop."""
        return await self._get(tenant_id, scope, fingerprint)

    @traced("runtime.config.store.diff")
    @timed("runtime.config.store.diff")
    def diff(
        self, tenant_id: str, scope: str, old_fingerprint: str, new_fingerprint: str
    ) -> ConfigDiff:
        """Flip list between two captures. Unknown fingerprints raise."""
        return run_await(self._diff(tenant_id, scope, old_fingerprint, new_fingerprint))

    async def _diff(
        self, tenant_id: str, scope: str, old_fingerprint: str, new_fingerprint: str
    ) -> ConfigDiff:
        try:
            async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
                repo = ConfigSnapshotRepository(session)
                old = await repo.get(tenant_id, scope, old_fingerprint)
                new = await repo.get(tenant_id, scope, new_fingerprint)
        except _SQLAlchemyError as exc:
            raise ConfigSnapshotError(f"config diff read failed: {exc}") from exc
        if old is None or new is None:
            missing = old_fingerprint if old is None else new_fingerprint
            raise ConfigSnapshotError(
                f"unknown config snapshot tenant_id={tenant_id} "
                f"scope={scope} fingerprint={missing[:12]}"
            )
        return diff_configs(old, new)

    @traced("runtime.config.store.adiff")
    @timed("runtime.config.store.adiff")
    async def adiff(
        self, tenant_id: str, scope: str, old_fingerprint: str, new_fingerprint: str
    ) -> ConfigDiff:
        """Async twin of diff, for callers already on a loop."""
        return await self._diff(tenant_id, scope, old_fingerprint, new_fingerprint)

    @traced("runtime.config.store.promote")
    @timed("runtime.config.store.promote")
    def promote(self, tenant_id: str, scope: str, fingerprint: str) -> bool:
        """Pin one fingerprint golden for the scope. False when absent."""
        promoted = run_await(self._promote(tenant_id, scope, fingerprint))
        logger.info(
            "config snapshot promoted tenant_id=%s scope=%s fingerprint=%s promoted=%s",
            tenant_id,
            scope,
            fingerprint[:12],
            promoted,
        )
        return promoted

    async def _promote(self, tenant_id: str, scope: str, fingerprint: str) -> bool:
        try:
            async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
                promoted = await ConfigSnapshotRepository(session).promote(
                    tenant_id, scope, fingerprint
                )
                await session.commit()
                return promoted
        except _SQLAlchemyError as exc:
            raise ConfigSnapshotError(f"config promote failed: {exc}") from exc

    @traced("runtime.config.store.apromote")
    @timed("runtime.config.store.apromote")
    async def apromote(self, tenant_id: str, scope: str, fingerprint: str) -> bool:
        """Async twin of promote, for callers already on a loop."""
        promoted = await self._promote(tenant_id, scope, fingerprint)
        logger.info(
            "config snapshot promoted tenant_id=%s scope=%s fingerprint=%s promoted=%s",
            tenant_id,
            scope,
            fingerprint[:12],
            promoted,
        )
        return promoted

    @traced("runtime.config.store.delete_expired")
    @timed("runtime.config.store.delete_expired")
    def delete_expired(self, tenant_id: str, before: datetime) -> int:
        """Delete one tenant's expired snapshots. Returns rows removed."""
        return run_await(self._delete_expired(tenant_id, before))

    async def _delete_expired(self, tenant_id: str, before: datetime) -> int:
        try:
            async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
                removed = await ConfigSnapshotRepository(session).delete_expired(tenant_id, before)
                await session.commit()
                return removed
        except _SQLAlchemyError as exc:
            raise ConfigSnapshotError(f"config janitor delete failed: {exc}") from exc

    @traced("runtime.config.store.adelete_expired")
    @timed("runtime.config.store.adelete_expired")
    async def adelete_expired(self, tenant_id: str, before: datetime) -> int:
        """Async twin of delete_expired; the janitor tick is the sole caller."""
        removed = await self._delete_expired(tenant_id, before)
        logger.info(
            "config janitor deleted tenant_id=%s removed=%d",
            tenant_id,
            removed,
        )
        return removed


class DbTableStatsStore:
    """Raw poll samples over the investigations database. Janitor home."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("runtime.store.stats.delete_older_than")
    @timed("runtime.store.stats.delete_older_than")
    async def delete_older_than(self, tenant_id: str, cutoff: datetime) -> int:
        """Delete one tenant's samples older than the cutoff. Returns rows removed."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            removed = await TableStatsRepository(session).delete_older_than(tenant_id, cutoff)
            await session.commit()
            return removed

    @traced("runtime.store.stats.delete_for_source")
    @timed("runtime.store.stats.delete_for_source")
    async def delete_for_source(self, tenant_id: str, datasource_id: str) -> int:
        """Delete every sample for one datasource. Returns rows removed."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            removed = await TableStatsRepository(session).delete_for_source(
                tenant_id, datasource_id
            )
            await session.commit()
            return removed


class DbDatasourceErasure:
    """One-transaction datasource teardown over the investigations chain.

    Snapshot plus signals plus samples share one session and one commit:
    a deleted datasource leaves no read-model behind. Async-only; the
    datasource delete route is the sole caller and already runs on a loop.
    """

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("runtime.store.erasure.erase")
    @timed("runtime.store.erasure.erase")
    async def aerase(self, tenant_id: str, datasource_id: str) -> dict[str, int]:
        """Remove snapshot, signals, and samples. Counts per table, all committed."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            snapshot = await CatalogSnapshotRepository(session).delete(tenant_id, datasource_id)
            signaled = await DatasourceSignalsRepository(session).delete(tenant_id, datasource_id)
            samples = await TableStatsRepository(session).delete_for_source(
                tenant_id, datasource_id
            )
            await session.commit()
        removed = {
            "snapshot": int(snapshot),
            "signals": int(signaled),
            "samples": samples,
        }
        logger.info(
            "datasource erased tenant_id=%s datasource_id=%s snapshot=%d signals=%d samples=%d",
            tenant_id,
            datasource_id,
            removed["snapshot"],
            removed["signals"],
            removed["samples"],
        )
        return removed


class DbSignalsStore:
    """Live liveness signals over the investigations database. Async-only;
    the poller and the verify route are the sole writers and both run on loops."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("runtime.store.signals.get")
    @timed("runtime.store.signals.get")
    async def aget(self, tenant_id: str, datasource_id: str) -> tuple[bool, datetime | None]:
        """Return (verified, verified_at). Absent row reads unverified."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await DatasourceSignalsRepository(session).get(tenant_id, datasource_id)

    @traced("runtime.store.signals.mark")
    @timed("runtime.store.signals.mark")
    async def amark_verified(
        self, tenant_id: str, datasource_id: str, verified: bool, at: datetime
    ) -> None:
        """Upsert one signal. The verify flag stays the source of truth."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            await DatasourceSignalsRepository(session).mark_verified(
                tenant_id, datasource_id, verified, at
            )
            await session.commit()
        logger.info(
            "signals row marked tenant_id=%s datasource_id=%s verified=%s",
            tenant_id,
            datasource_id,
            verified,
        )

    @traced("runtime.store.signals.list")
    @timed("runtime.store.signals.list")
    async def alist_sources(self, tenant_id: str) -> tuple[str, ...]:
        """Every datasource_id with a signals row for one tenant."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await DatasourceSignalsRepository(session).list_sources(tenant_id)

    @traced("runtime.store.signals.delete")
    @timed("runtime.store.signals.delete")
    async def adelete(self, tenant_id: str, datasource_id: str) -> bool:
        """Remove one signal. False when absent; idempotent."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            removed = await DatasourceSignalsRepository(session).delete(tenant_id, datasource_id)
            await session.commit()
            return removed


class DbQueryBankStore:
    """QueryBankPort backed by the investigations database."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("runtime.store.bank.put")
    @timed("runtime.store.bank.put")
    def save(self, entry: SavedQuery) -> SavedQuery:
        """Upsert one template. Existing ids return stored (counters preserved)."""
        return run_await(self._save(entry))

    async def _save(self, entry: SavedQuery) -> SavedQuery:
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await QueryBankRepository(session).put(entry)
            await session.commit()
            logger.info(
                "query bank stored tenant_id=%s tables=%d",
                stored.tenant_id,
                len(stored.tables),
            )
            return stored

    @traced("runtime.store.bank.record")
    @timed("runtime.store.bank.record")
    def record_execution(
        self, tenant_id: str, query_id: str, at: datetime, catalog_hash: str
    ) -> SavedQuery | None:
        """Atomic increment plus stamp. None when the template is absent."""
        return run_await(self._record(tenant_id, query_id, at, catalog_hash))

    async def _record(
        self, tenant_id: str, query_id: str, at: datetime, catalog_hash: str
    ) -> SavedQuery | None:
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await QueryBankRepository(session).record(
                tenant_id, query_id, at, catalog_hash
            )
            await session.commit()
            return stored

    @traced("runtime.store.bank.get")
    @timed("runtime.store.bank.get")
    def get(self, tenant_id: str, query_id: str) -> SavedQuery | None:
        """Return one template, or None when absent."""
        return run_await(self._get(tenant_id, query_id))

    async def _get(self, tenant_id: str, query_id: str) -> SavedQuery | None:
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await QueryBankRepository(session).get(tenant_id, query_id)

    @traced("runtime.store.bank.list")
    @timed("runtime.store.bank.list")
    def list(self, tenant_id: str, limit: int = 100) -> _SavedQueryList:
        """Hottest templates first: execution count desc, created asc."""
        return run_await(self._list(tenant_id, limit))

    async def _list(self, tenant_id: str, limit: int) -> _SavedQueryList:
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await QueryBankRepository(session).list(tenant_id, limit)


class DbTableFailureStore:
    """Database-backed failure ledger. Async-only; callers run on a loop."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("runtime.store.failures.record")
    @timed("runtime.store.failures.record")
    async def record_batch(self, failures: tuple[TableFailure, ...]) -> int:
        """Upsert one batch, latest-wins. Returns rows written."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            written = await TableFailureRepository(session).record_batch(failures)
            await session.commit()
        logger.info(
            "failure ledger recorded failures=%d",
            written,
        )
        return written

    @traced("runtime.store.failures.resolve")
    @timed("runtime.store.failures.resolve")
    async def resolve_keys(self, tenant_id: str, datasource_id: str, keys: tuple[str, ...]) -> int:
        """Delete resolved keys. Returns rows resolved."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            resolved = await TableFailureRepository(session).resolve_keys(
                tenant_id, datasource_id, keys
            )
            await session.commit()
        if resolved:
            logger.info(
                "failure ledger resolved tenant_id=%s datasource_id=%s resolved=%d",
                tenant_id,
                datasource_id,
                resolved,
            )
        return resolved

    @traced("runtime.store.failures.unresolved")
    @timed("runtime.store.failures.unresolved")
    async def unresolved_for(self, tenant_id: str, datasource_id: str) -> tuple[TableFailure, ...]:
        """Retry set, ordered by key."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await TableFailureRepository(session).unresolved_for(tenant_id, datasource_id)

    @traced("runtime.store.failures.counts")
    @timed("runtime.store.failures.counts")
    async def counts_for(self, tenant_id: str, datasource_id: str) -> dict[str, int]:
        """Unresolved counts keyed by 'stage:outcome'."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await TableFailureRepository(session).counts_for(tenant_id, datasource_id)


__all__ = [
    "DbCatalogStore",
    "DbDatasourceErasure",
    "DbQueryBankStore",
    "DbSignalsStore",
    "DbTableFailureStore",
    "DbTableStatsStore",
]
