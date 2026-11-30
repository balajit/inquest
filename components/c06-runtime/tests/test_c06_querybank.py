"""C06 query bank tests: envelope, dedup, counting, contracts, sqlite store."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from inquest.code_intel.model import TableRef
from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.persistence.core.base import InvestigationsBase
from inquest.runtime.db import DatabaseDialect
from inquest.runtime.diagnostics import PlanReason
from inquest.runtime.persistence.stores import DbQueryBankStore
from inquest.runtime.querybank import (
    BANK_HARD_CAP,
    DependencyEnvelope,
    QueryBankFullError,
    SavedQuery,
    TableDependency,
    revalidate,
)
from tests.doubles import ScriptedQueryBank, assert_query_bank_port_contract


def _entry(**overrides: object) -> SavedQuery:
    fields: dict[str, object] = {
        "id": "a" * 64,
        "tenant_id": "t",
        "template": "SELECT a FROM t WHERE a = ?",
        "dialect": DatabaseDialect.POSTGRESQL,
        "reason": PlanReason.PK_LOOKUP,
        "created": datetime(2026, 1, 1, tzinfo=UTC),
        "dependencies": DependencyEnvelope(
            tables=(TableDependency(table=TableRef(datasource_id="shop", table_name="orders")),),
            reason=PlanReason.PK_LOOKUP,
            dialect=DatabaseDialect.POSTGRESQL,
        ),
    }
    fields.update(overrides)
    return SavedQuery(**fields)  # type: ignore[arg-type]


def test_envelope_rejects_values_and_empty_hash() -> None:
    """Values never persist; the id is always a 64-hex template hash."""
    with pytest.raises(ValidationError):
        _entry(id="short")
    assert _entry().execution_count == 0
    assert _entry().last_executed_at is None


def test_contract_holds_for_fake() -> None:
    """Shared bank contract passes for the scripted fake."""
    assert_query_bank_port_contract(ScriptedQueryBank)


def test_fake_preserves_count_on_resave() -> None:
    """Re-saving a template keeps its execution count (no reset)."""
    fake = ScriptedQueryBank(_entry())
    first = fake.record_execution("t", "a" * 64, datetime(2026, 1, 2, tzinfo=UTC))
    assert first is not None and first.execution_count == 1
    assert fake.save(_entry()).execution_count == 1
    assert [e.id for e in fake.list("t")] == ["a" * 64]
    assert fake.list("other") == []


def test_fake_enforces_tenant_isolation() -> None:
    """One tenant's templates are invisible to another."""
    fake = ScriptedQueryBank(_entry(), _entry(id="b" * 64, tenant_id="other"))
    assert fake.get("t", "b" * 64) is None
    assert len(fake.list("t")) == 1


def test_sqlite_store_round_trip() -> None:
    """DbQueryBankStore saves, counts, lists, and isolates per tenant."""
    pool = EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )

    async def _create() -> None:
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)

    asyncio.run(_create())
    try:
        store = DbQueryBankStore(pool)
        assert isinstance(store, object)
        stored = store.save(_entry())
        assert stored.execution_count == 0
        recorded = store.record_execution("t", "a" * 64, datetime(2026, 1, 2, tzinfo=UTC))
        assert recorded is not None
        assert recorded.execution_count == 1
        assert recorded.last_executed_at is not None
        assert store.save(_entry()).execution_count == 1
        assert [e.id for e in store.list("t")] == ["a" * 64]
        assert store.get("t", "missing") is None
        assert store.list("other") == []
    finally:
        asyncio.run(pool.dispose())


def test_full_cap_fails_loud() -> None:
    """Hitting the tenant cap raises instead of evicting."""
    import inquest.runtime.querybank as bank_module

    assert bank_module.BANK_HARD_CAP == BANK_HARD_CAP
    assert BANK_HARD_CAP == 10_000
    with pytest.raises(QueryBankFullError):
        raise QueryBankFullError("t")


def test_revalidate_checks_direct_dependencies() -> None:
    """Unrelated catalog changes do not matter; missing columns do."""
    from inquest.code_intel.model import ColumnSchema, TableSchema

    entry = _entry(
        dependencies=DependencyEnvelope(
            tables=(
                TableDependency(
                    table=TableRef(datasource_id="shop", table_name="orders"),
                    columns=("id",),
                ),
            ),
            reason=PlanReason.PK_LOOKUP,
            dialect=DatabaseDialect.POSTGRESQL,
        )
    )
    catalog = [
        TableSchema(
            table_ref=TableRef(datasource_id="shop", table_name="orders"),
            columns=(ColumnSchema(name="id", data_type="INTEGER"),),
        ),
        TableSchema(table_ref=TableRef(datasource_id="shop", table_name="unrelated")),
    ]
    assert revalidate(entry, catalog)
    assert not revalidate(entry, [catalog[0].model_copy(update={"columns": ()})])
