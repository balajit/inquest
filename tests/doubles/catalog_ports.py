"""Catalog port fakes for consumer tests. Delegating, never diverging."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime

from inquest.code_intel.model import TableSchema
from inquest.runtime.db import (
    CatalogSnapshotPort,
    DatabaseCatalogPort,
    DatabaseCatalogRequest,
    DatabaseCatalogResult,
    DatabaseDialect,
    StoredCatalog,
    TableFailure,
    TableFailureStorePort,
    TableOutcome,
)


class ScriptedTableFailures:
    """Failure ledger fake. Latest-wins per key, tenant-isolated, in memory."""

    def __init__(self, *failures: TableFailure) -> None:
        self._rows: dict[tuple[str, str, str], TableFailure] = {
            (f.tenant_id, f.datasource_id, f.qualified_key): f for f in failures
        }

    def record(self, failure: TableFailure) -> TableFailure:
        """Seed one row directly, latest-wins like the store."""
        key = (failure.tenant_id, failure.datasource_id, failure.qualified_key)
        existing = self._rows.get(key)
        if existing is not None and existing.last_run_id != failure.last_run_id:
            failure = failure.model_copy(update={"attempts": existing.attempts + 1})
        self._rows[key] = failure
        return failure

    async def record_batch(self, failures: tuple[TableFailure, ...]) -> int:
        """Upsert one batch. Returns rows written."""
        for failure in failures:
            self.record(failure)
        return len(failures)

    async def resolve_keys(self, tenant_id: str, datasource_id: str, keys: tuple[str, ...]) -> int:
        """Drop resolved keys. Returns rows resolved."""
        resolved = 0
        for key in keys:
            if self._rows.pop((tenant_id, datasource_id, key), None) is not None:
                resolved += 1
        return resolved

    async def unresolved_for(self, tenant_id: str, datasource_id: str) -> tuple[TableFailure, ...]:
        """Retry set, ordered by key."""
        rows = [
            failure
            for (tenant, source, _), failure in self._rows.items()
            if tenant == tenant_id and source == datasource_id
        ]
        return tuple(sorted(rows, key=lambda failure: failure.qualified_key))

    async def unresolved_keys(self, tenant_id: str, datasource_id: str) -> tuple[str, ...]:
        """Retry keys only, ordered."""
        return tuple(
            failure.qualified_key for failure in await self.unresolved_for(tenant_id, datasource_id)
        )

    async def counts_for(self, tenant_id: str, datasource_id: str) -> dict[str, int]:
        """Unresolved counts keyed by 'stage:outcome'."""
        counts: dict[str, int] = {}
        for failure in await self.unresolved_for(tenant_id, datasource_id):
            key = f"{failure.stage.value}:{failure.outcome.value}"
            counts[key] = counts.get(key, 0) + 1
        return counts


def assert_failure_store_contract(make: Callable[[], TableFailureStorePort]) -> None:
    """Shared ledger seam shape: latest-wins, resolve, counts, isolation."""
    from inquest.runtime.db import FailureStage

    async def _check() -> None:
        port = make()
        assert isinstance(port, TableFailureStorePort)

        def _failure(
            key: str, run: str, outcome: TableOutcome = TableOutcome.GUARDED
        ) -> TableFailure:
            return TableFailure(
                tenant_id="t",
                datasource_id="shop",
                qualified_key=key,
                stage=FailureStage.STRUCTURE,
                outcome=outcome,
                first_run_id="run-1",
                last_run_id=run,
            )

        assert await port.unresolved_for("t", "shop") == ()
        assert await port.counts_for("t", "shop") == {}
        assert await port.record_batch((_failure("orders", "run-1"),)) == 1
        assert await port.record_batch((_failure("orders", "run-2"),)) == 1
        (row,) = await port.unresolved_for("t", "shop")
        assert row.attempts == 2
        assert row.last_run_id == "run-2"
        assert await port.counts_for("t", "shop") == {"structure:guarded": 1}
        assert await port.unresolved_for("other", "shop") == ()
        assert await port.resolve_keys("t", "shop", ("orders",)) == 1
        assert await port.resolve_keys("t", "shop", ("orders",)) == 0
        assert await port.unresolved_for("t", "shop") == ()

    asyncio.run(_check())


class ScriptedCatalog:
    """Catalog port fake returning a canned snapshot for one tenant."""

    def __init__(
        self,
        *tables: TableSchema,
        tenant_id: str = "t",
        datasource_id: str = "shop",
        dialect: DatabaseDialect = DatabaseDialect.POSTGRESQL,
        snapshot: StoredCatalog | None = None,
    ) -> None:
        self._tenant_id = tenant_id
        self._result = DatabaseCatalogResult(
            tables=tuple(tables),
            dialect=dialect,
            reflected_at=datetime.now(UTC),
            from_snapshot=True,
        )
        self._datasource_id = datasource_id
        self._snapshot = snapshot

    async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
        """Return the canned catalog for the owning tenant; empty otherwise."""
        if request.tenant_id != self._tenant_id:
            return DatabaseCatalogResult(
                tables=(),
                dialect=self._result.dialect,
                reflected_at=datetime.now(UTC),
            )
        return self._result

    async def read_snapshot(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Return the seeded snapshot, or None when absent or foreign."""
        if (tenant_id, datasource_id) != (self._tenant_id, self._datasource_id):
            return None
        return self._snapshot


class PresetSnapshots:
    """CatalogSnapshotPort fake. One stored snapshot per (tenant, datasource)."""

    def __init__(self, *snapshots: StoredCatalog) -> None:
        self._snapshots = {(s.tenant_id, s.datasource_id): s for s in snapshots}

    def get(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Return the stored snapshot, or None when absent."""
        return self._snapshots.get((tenant_id, datasource_id))

    def put(self, snapshot: StoredCatalog) -> StoredCatalog:
        """Upsert one snapshot. Returns it as stored."""
        self._snapshots[(snapshot.tenant_id, snapshot.datasource_id)] = snapshot
        return snapshot

    def touch(self, tenant_id: str, datasource_id: str, at: datetime) -> None:
        """Mark a rescan. Timestamps are irrelevant to the fake."""

    async def aget(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Async twin of get; the map needs no bridge."""
        return self.get(tenant_id, datasource_id)

    async def aput(self, snapshot: StoredCatalog) -> StoredCatalog:
        """Async twin of put; the map needs no bridge."""
        return self.put(snapshot)

    async def atouch(self, tenant_id: str, datasource_id: str, at: datetime) -> None:
        """Async twin of touch; the map needs no bridge."""
        self.touch(tenant_id, datasource_id, at)


def assert_snapshot_port_contract(make: Callable[[], CatalogSnapshotPort]) -> None:
    """Shared snapshot seam shape: stored snapshots round-trip per tenant."""
    from inquest.code_intel.model import ColumnSchema, TableRef

    port = make()
    assert isinstance(port, CatalogSnapshotPort)
    assert port.get("t", "shop") is None
    table = TableSchema(
        table_ref=TableRef(datasource_id="shop", table_name="orders"),
        columns=(ColumnSchema(name="offer_id", data_type="TEXT"),),
        primary_key=(),
        foreign_keys=(),
    )
    namespaced = TableSchema(
        table_ref=TableRef(datasource_id="shop", schema_name="billing", table_name="invoices"),
        columns=(ColumnSchema(name="id", data_type="INTEGER"),),
        primary_key=("id",),
        foreign_keys=(),
    )
    assert namespaced.schema_name == "billing"
    now = datetime.now(UTC)
    snapshot = StoredCatalog(
        tenant_id="t",
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        fingerprint="fp-1",
        tables=(table, namespaced),
        reflected_at=now,
        checked_at=now,
    )
    assert port.put(snapshot) == snapshot
    assert port.get("t", "shop") == snapshot
    assert port.get("other", "shop") is None
    port.touch("t", "shop", now)

    with_signals = snapshot.model_copy(
        update={
            "datasource_id": "shop-counts",
            "counts": {"orders": 7},
            "counts_at": now,
            "outcomes": {"orders": TableOutcome.GUARDED},
            "missing_fk_targets": ("ghost.ref",),
        }
    )
    assert port.put(with_signals) == with_signals
    assert port.get("t", "shop-counts") == with_signals
    assert port.get("t", "shop") == snapshot

    async def _async_round_trip() -> None:
        assert await port.aget("t", "shop") == snapshot
        assert await port.aget("other", "shop") is None
        assert await port.aput(snapshot) == snapshot
        await port.atouch("t", "shop", now)

    asyncio.run(_async_round_trip())


def assert_catalog_port_contract(make: Callable[[], DatabaseCatalogPort]) -> None:
    """Shared catalog port shape: snapshot round-trips per tenant."""
    from pydantic import SecretStr

    from inquest.code_intel.model import TableRef
    from inquest.runtime.db import DatabaseCatalogRequest, DatasourceRef, StoredCatalog

    async def _check() -> None:
        port = make()
        assert isinstance(port, DatabaseCatalogPort)
        table = TableSchema(
            table_ref=TableRef(datasource_id="shop", table_name="orders"),
            columns=(),
            primary_key=(),
            foreign_keys=(),
        )
        fake = ScriptedCatalog(table)
        assert isinstance(fake, DatabaseCatalogPort)
        request = DatabaseCatalogRequest(
            tenant_id="t",
            source=DatasourceRef(
                datasource_id="shop",
                dialect=DatabaseDialect.POSTGRESQL,
                dsn=SecretStr("postgresql+asyncpg://u:p@localhost/db"),
            ),
        )
        found = await fake.capture(request)
        assert [t.table_ref.table_name for t in found.tables] == ["orders"]
        assert found.from_snapshot is True
        other = await fake.capture(
            DatabaseCatalogRequest(
                tenant_id="other",
                source=DatasourceRef(
                    datasource_id="shop",
                    dialect=DatabaseDialect.POSTGRESQL,
                    dsn=SecretStr("postgresql+asyncpg://u:p@localhost/db"),
                ),
            )
        )
        assert other.tables == ()
        assert await fake.read_snapshot("t", "shop") is None
        assert await fake.read_snapshot("other", "shop") is None
        from datetime import UTC, datetime

        seeded = ScriptedCatalog(
            table,
            snapshot=StoredCatalog(
                tenant_id="t",
                datasource_id="shop",
                dialect=DatabaseDialect.POSTGRESQL,
                fingerprint="fp-1",
                tables=(table,),
                reflected_at=datetime.now(UTC),
                checked_at=datetime.now(UTC),
            ),
        )
        assert isinstance(seeded, DatabaseCatalogPort)
        assert await seeded.read_snapshot("t", "shop") is not None
        assert await seeded.read_snapshot("t", "ghost") is None

    asyncio.run(_check())


__all__ = [
    "PresetSnapshots",
    "ScriptedCatalog",
    "assert_catalog_port_contract",
    "assert_snapshot_port_contract",
]
