"""C06 failure ledger: refusals continue the capture and persist per-table failures."""

from __future__ import annotations

import asyncio

from pydantic import SecretStr

from inquest.profiles.grants import Grant, GrantService
from inquest.runtime.config import RuntimeConfig
from inquest.runtime.db import (
    DatabaseCatalogRequest,
    DatabaseCatalogService,
    DatabaseDialect,
    DatasourceRef,
    FailureStage,
    InMemoryCatalogStore,
    ReflectedTable,
    TableFailure,
    TableFailureStorePort,
    TableOutcome,
)


def _grants(*resources: str) -> GrantService:
    service = GrantService()
    for resource in resources:
        service.issue(
            Grant(
                tenant_id="acme-billing",
                capability="db.read",
                datasource_id="shop",
                resource=resource,
            )
        )
    return service


def _table(name: str, schema: str = "") -> ReflectedTable:
    return ReflectedTable(name=name, schema_name=schema or None)


def _request(**overrides: object) -> DatabaseCatalogRequest:
    fields: dict[str, object] = {
        "tenant_id": "acme-billing",
        "source": DatasourceRef(
            datasource_id="shop",
            dialect=DatabaseDialect.POSTGRESQL,
            dsn=SecretStr("postgresql+asyncpg://u:p@db.internal/db"),
        ),
        "force_refresh": True,
    }
    fields.update(overrides)
    return DatabaseCatalogRequest(**fields)  # type: ignore[arg-type]


def test_refusal_continues_capture_and_records_refused() -> None:
    """One refused table no longer aborts the capture; it is recorded and skipped."""
    from tests.doubles import ScriptedTableFailures

    failures = ScriptedTableFailures()
    service = DatabaseCatalogService(
        _grants("orders"), InMemoryCatalogStore(), RuntimeConfig(), failures
    )

    async def _reflect(
        source: object,
        table_allowlist: object = None,
        count_timeout_s: object = None,
        count_budget_s: object = None,
    ) -> list[ReflectedTable]:
        _ = (source, table_allowlist, count_timeout_s, count_budget_s)
        return [_table("orders"), _table("customers")]

    service._reflect = _reflect  # type: ignore[method-assign]
    result = asyncio.run(service.capture(_request()))

    assert [t.table_ref.table_name for t in result.tables] == ["orders"]
    assert result.outcomes.get("customers") is TableOutcome.REFUSED
    (failure,) = [f for f in result.failures if f.qualified_key == "customers"]
    assert failure.stage is FailureStage.GRANT_ADMIT
    assert failure.outcome is TableOutcome.REFUSED
    assert failure.attempts == 1
    assert asyncio.run(failures.unresolved_keys("acme-billing", "shop")) == ("customers",)


def test_guarded_tables_persist_failures_with_stage() -> None:
    """Non-OK reflected outcomes land in the ledger with their stage."""
    from tests.doubles import ScriptedTableFailures

    failures = ScriptedTableFailures()
    service = DatabaseCatalogService(
        _grants("orders", "events"), InMemoryCatalogStore(), RuntimeConfig(), failures
    )

    async def _reflect(
        source: object,
        table_allowlist: object = None,
        count_timeout_s: object = None,
        count_budget_s: object = None,
    ) -> list[ReflectedTable]:
        _ = (source, table_allowlist, count_timeout_s, count_budget_s)
        guarded = _table("orders").model_copy(
            update={"outcome": TableOutcome.GUARDED, "failure_stage": FailureStage.STRUCTURE}
        )
        return [guarded, _table("events")]

    service._reflect = _reflect  # type: ignore[method-assign]
    result = asyncio.run(service.capture(_request()))

    assert [t.table_ref.table_name for t in result.tables] == ["orders", "events"]
    assert result.outcomes.get("orders") is TableOutcome.GUARDED
    (failure,) = [f for f in result.failures if f.qualified_key == "orders"]
    assert failure.stage is FailureStage.STRUCTURE
    assert asyncio.run(failures.counts_for("acme-billing", "shop")) == {
        "structure:guarded": 1,
    }


def test_failures_only_retry_scopes_to_unresolved() -> None:
    """A retry run reflects only the ledger's unresolved keys and resolves them."""
    from tests.doubles import ScriptedTableFailures

    failures = ScriptedTableFailures()
    failures.record(
        TableFailure(
            tenant_id="acme-billing",
            datasource_id="shop",
            qualified_key="customers",
            stage=FailureStage.GRANT_ADMIT,
            outcome=TableOutcome.REFUSED,
            reason="no_match",
            first_run_id="run-1",
            last_run_id="run-1",
        )
    )
    service = DatabaseCatalogService(
        _grants("orders", "customers"), InMemoryCatalogStore(), RuntimeConfig(), failures
    )
    seen: list[object] = []

    async def _reflect(
        source: object,
        table_allowlist: object = None,
        count_timeout_s: object = None,
        count_budget_s: object = None,
    ) -> list[ReflectedTable]:
        _ = (source, count_timeout_s, count_budget_s)
        seen.append(table_allowlist)
        return [_table("orders"), _table("customers")]

    service._reflect = _reflect  # type: ignore[method-assign]
    result = asyncio.run(service.capture(_request(retry_keys=("customers",))))

    assert seen == [("customers",)]
    assert [t.table_ref.table_name for t in result.tables] == ["customers"]
    assert asyncio.run(failures.unresolved_keys("acme-billing", "shop")) == ()


def test_fake_meets_failure_store_contract() -> None:
    """ScriptedTableFailures shares the ledger seam semantics."""
    from tests.doubles import ScriptedTableFailures, assert_failure_store_contract

    assert_failure_store_contract(ScriptedTableFailures)


def test_db_failure_store_round_trip() -> None:
    """DbTableFailureStore persists latest-wins rows on sqlite with isolation."""
    from inquest.foundation.persistence import DatabaseName, EnginePool
    from inquest.foundation.persistence.core.base import InvestigationsBase
    from inquest.runtime.db import TableFailure
    from inquest.runtime.persistence.stores import DbTableFailureStore

    def _failure(key: str, run: str) -> TableFailure:
        return TableFailure(
            tenant_id="acme-billing",
            datasource_id="shop",
            qualified_key=key,
            stage=FailureStage.COUNTS,
            outcome=TableOutcome.TIMEOUT,
            reason="budget",
            first_run_id="run-1",
            last_run_id=run,
        )

    async def scenario() -> None:
        pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        try:
            async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
                await conn.run_sync(InvestigationsBase.metadata.create_all)
            store = DbTableFailureStore(pool)
            assert isinstance(store, TableFailureStorePort)
            assert await store.unresolved_for("acme-billing", "shop") == ()
            assert await store.record_batch((_failure("orders", "run-1"),)) == 1
            assert await store.record_batch((_failure("orders", "run-2"),)) == 1
            (row,) = await store.unresolved_for("acme-billing", "shop")
            assert row.stage is FailureStage.COUNTS
            assert row.attempts == 2
            assert row.last_run_id == "run-2"
            assert await store.counts_for("acme-billing", "shop") == {"counts:timeout": 1}
            assert await store.unresolved_for("other", "shop") == ()
            assert await store.resolve_keys("acme-billing", "shop", ("orders",)) == 1
            assert await store.resolve_keys("acme-billing", "shop", ("orders",)) == 0
            assert await store.unresolved_for("acme-billing", "shop") == ()
        finally:
            await pool.dispose()

    asyncio.run(scenario())
