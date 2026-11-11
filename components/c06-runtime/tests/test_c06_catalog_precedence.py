"""Catalog grant precedence: qualified-first check with bare fallback."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import SecretStr

from inquest.profiles.grants import Grant, GrantService
from inquest.runtime.db import (
    DatabaseCatalogRequest,
    DatabaseCatalogService,
    DatabaseDialect,
    DatasourceRef,
    DatasourceRefusedError,
    InMemoryCatalogStore,
    ReflectedTable,
    TableOutcome,
    admit_tables,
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


def test_qualified_grant_admits_schema_table() -> None:
    """A schema-scoped grant admits its own table; the form is recorded."""
    admitted, forms = admit_tables(
        _grants("billing.orders"), "acme-billing", "shop", [_table("orders", "billing")]
    )
    assert [table.name for table in admitted] == ["orders"]
    assert forms == {"billing.orders": "billing.orders"}


def test_qualified_grant_does_not_leak_to_other_tables() -> None:
    """Schema-scoped grants never cover sibling tables."""
    with pytest.raises(DatasourceRefusedError) as exc_info:
        admit_tables(
            _grants("billing.orders"),
            "acme-billing",
            "shop",
            [_table("customers", "billing")],
        )
    assert exc_info.value.table == "billing.customers"


def test_bare_grant_admits_schema_table_as_fallback() -> None:
    """Legacy bare grants still admit schema-qualified tables."""
    admitted, forms = admit_tables(
        _grants("orders"), "acme-billing", "shop", [_table("orders", "billing")]
    )
    assert [table.name for table in admitted] == ["orders"]
    assert forms == {"billing.orders": "orders"}


def test_no_grant_refuses_closed() -> None:
    """No matching grant fails the capture naming the table."""
    with pytest.raises(DatasourceRefusedError) as exc_info:
        admit_tables(_grants(), "acme-billing", "shop", [_table("orders", "billing")])
    assert exc_info.value.table == "billing.orders"


def test_refusal_names_tried_forms() -> None:
    """The refusal carries every grant form it tried, for attribution."""
    with pytest.raises(DatasourceRefusedError) as exc_info:
        admit_tables(_grants(), "acme-billing", "shop", [_table("orders", "billing")])
    assert exc_info.value.forms == ("billing.orders", "orders")


def test_capture_result_records_admitting_forms() -> None:
    """Live capture results name the admitting grant form per table."""
    service = DatabaseCatalogService(_grants("billing.orders"), InMemoryCatalogStore())

    async def _reflect(
        source: object,
        table_allowlist: object = None,
        count_timeout_s: object = None,
        count_budget_s: object = None,
    ) -> list[ReflectedTable]:
        _ = (source, table_allowlist, count_timeout_s, count_budget_s)
        return [_table("orders", "billing"), _table("events", "billing")]

    service._reflect = _reflect  # type: ignore[method-assign]
    request = DatabaseCatalogRequest(
        tenant_id="acme-billing",
        source=DatasourceRef(
            datasource_id="shop",
            dialect=DatabaseDialect.POSTGRESQL,
            dsn=SecretStr("postgresql+asyncpg://u:p@db.internal/db"),
        ),
        force_refresh=True,
    )
    partial = asyncio.run(service.capture(request))
    assert [t.table_ref.table_name for t in partial.tables] == ["orders"]
    assert partial.outcomes.get("billing.events") is TableOutcome.REFUSED
    assert [f.qualified_key for f in partial.failures] == ["billing.events"]
    allowed = DatabaseCatalogService(_grants("billing.orders", "events"), InMemoryCatalogStore())
    allowed._reflect = _reflect  # type: ignore[method-assign]
    result = asyncio.run(allowed.capture(request))
    assert result.grant_forms == {"billing.orders": "billing.orders", "billing.events": "events"}
    assert result.from_snapshot is False
