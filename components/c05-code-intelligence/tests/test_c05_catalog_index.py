"""Catalog index tests: schema grouping, qualified matching, owns, hot flags."""

from __future__ import annotations

from inquest.code_intel import (
    ColumnSchema,
    DbOperation,
    DbOperationRef,
    OutcomeStatus,
    RevisionScope,
    SymbolRef,
    TableRef,
    TableSchema,
    build_catalog_index,
    content_key_for,
    grant_resource_forms,
    match_table,
)


def _table(schema: str, name: str, datasource_id: str = "shop") -> TableSchema:
    return TableSchema(
        table_ref=TableRef(
            datasource_id=datasource_id,
            schema_name=schema or None,
            table_name=name,
        ),
        columns=(ColumnSchema(name="id", data_type="INTEGER"),),
        primary_key=("id",),
        foreign_keys=(),
    )


def _op(name: str, schema: str | None = None) -> DbOperationRef:
    return DbOperationRef(
        symbol_ref=SymbolRef(
            scope=RevisionScope(repo_ref="acme/app", revision="rev-001"),
            qualified_name="acme.app.Orders#list",
            content_key=content_key_for("select"),
        ),
        table_ref=TableRef(datasource_id="shop", schema_name=schema, table_name=name),
        operation=DbOperation.SELECT,
        confidence=OutcomeStatus.PARTIAL,
    )


def _catalog() -> list[TableSchema]:
    return [
        _table("billing", "orders"),
        _table("billing", "customers"),
        _table("archive", "orders"),
        _table("public", "PRODUCTS"),
        _table("", "events"),
    ]


def test_schema_property_empty_when_unreported() -> None:
    """Schema accessor returns the owner or empty, never None."""
    assert _table("billing", "orders").schema_name == "billing"
    assert _table("", "events").schema_name == ""


def test_grant_resource_forms_qualified_first() -> None:
    """Qualified form leads; schema-less tables yield the bare form only."""
    assert grant_resource_forms("billing", "orders") == ("billing.orders", "orders")
    assert grant_resource_forms("", "events") == ("events",)


def test_match_table_qualified_case_insensitive() -> None:
    """Qualified refs pin (schema, name) ignoring case."""
    catalog = _catalog()
    assert match_table(catalog, "billing", "orders") is catalog[0]
    assert match_table(catalog, "PUBLIC", "products") is catalog[3]
    assert match_table(catalog, "billing", "missing") is None


def test_match_table_bare_resolves_only_when_unambiguous() -> None:
    """Bare refs resolve singletons and refuse to guess across schemas."""
    catalog = _catalog()
    assert match_table(catalog, None, "customers") is catalog[1]
    assert match_table(catalog, None, "orders") is None
    assert match_table(catalog, None, "ghost") is None


def test_qualified_match_falls_back_to_unambiguous_bare() -> None:
    """A qualified ref links a schema-less table when the bare name is unique."""
    result = build_catalog_index(
        [_table("", "events")],
        (_op("events", "public"), _op("ghost", "public")),
        datasource_id="shop",
    )
    (node,) = result.schemas
    (member,) = node.tables
    assert member.code_hits == 1
    assert member.outcome is OutcomeStatus.RESOLVED
    assert result.missing == ("ghost",)
    assert result.ambiguous == ()


def test_qualified_owns_fire_only_on_their_schema() -> None:
    """Qualified owns entries name one schema's table, like ranking."""
    result = build_catalog_index(
        [_table("billing", "orders"), _table("archive", "orders")],
        owns=("billing.orders",),
        datasource_id="shop",
    )
    by_schema = {
        (node.schema_name, member.table.table_name): member
        for node in result.schemas
        for member in node.tables
    }
    assert by_schema[("billing", "orders")].owned is True
    assert by_schema[("archive", "orders")].owned is False


def test_build_catalog_index_groups_and_signals() -> None:
    """Index groups by schema, counts hits, and flags owned plus hot tables."""
    catalog = _catalog()
    operations = (
        _op("orders", "billing"),
        _op("orders", "billing"),
        _op('"billing"."orders"'),
        _op("customers"),
        _op("orders"),
        _op("products", "public"),
        _op("ghost"),
        _op("events"),
    )
    result = build_catalog_index(
        catalog,
        operations,
        owns=("ORDERS", "customers"),
        row_counts={
            "billing.orders": 1500,
            "archive.orders": 10,
            "orders": 9999,
            "customers": 0,
        },
        datasource_id="shop",
    )
    assert result.datasource_id == "shop"
    assert [node.schema_name for node in result.schemas] == [
        "",
        "archive",
        "billing",
        "public",
    ]
    assert result.missing == ("ghost",)
    assert result.ambiguous == ("orders",)
    by_name = {
        (node.schema_name, member.table.table_name): member
        for node in result.schemas
        for member in node.tables
    }
    billing_orders = by_name[("billing", "orders")]
    assert billing_orders.code_hits == 3
    assert billing_orders.outcome is OutcomeStatus.RESOLVED
    assert billing_orders.owned is True
    assert billing_orders.row_count == 1500
    assert billing_orders.hot is True
    archive_orders = by_name[("archive", "orders")]
    assert archive_orders.code_hits == 0
    assert archive_orders.outcome is OutcomeStatus.UNRESOLVED
    assert archive_orders.owned is True
    assert archive_orders.row_count == 10
    assert archive_orders.hot is False
    customers = by_name[("billing", "customers")]
    assert customers.code_hits == 1
    assert customers.owned is True
    assert customers.row_count == 0
    assert customers.hot is False
    products = by_name[("public", "PRODUCTS")]
    assert products.code_hits == 1
    assert products.row_count is None
    assert products.hot is False
    events = by_name[("", "events")]
    assert events.code_hits == 1
    assert events.outcome is OutcomeStatus.RESOLVED


def test_build_catalog_index_resolves_datasource_id() -> None:
    """Explicit datasource wins; otherwise the first table's carries."""
    catalog = _catalog()
    assert build_catalog_index(catalog).datasource_id == "shop"
    assert build_catalog_index(catalog, datasource_id="other").datasource_id == "other"
    assert build_catalog_index([]).datasource_id == "default"
