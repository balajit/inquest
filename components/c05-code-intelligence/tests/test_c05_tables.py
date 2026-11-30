"""Table-link unit tests: static DDL catalogs and operation linking."""

from __future__ import annotations

from inquest.code_intel import (
    CodeDdlDocument,
    CodeFactsDocument,
    CodeTableLinkPort,
    CodeTableLinkRequest,
    ColumnSchema,
    DbOperation,
    DbOperationRef,
    OutcomeStatus,
    RevisionScope,
    SymbolRef,
    TableRef,
    TableSchema,
    build_code_intelligence_services,
    link_tables,
    parse_ddl,
    parse_source,
    resolve_facts,
)

_SCHEMA = """
-- catalog schema
CREATE TABLE IF NOT EXISTS public.product (
    sku VARCHAR(32) PRIMARY KEY,
    price_cents INTEGER NOT NULL,
    status TEXT DEFAULT 'in_stock',
    meta JSONB,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now()
);
CREATE TABLE "order" (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sku VARCHAR(32) NOT NULL REFERENCES public.product (sku),
    quantity INT NOT NULL,
    note TEXT DEFAULT 'a,b',
    CONSTRAINT order_pk PRIMARY KEY (id)
);
CREATE TABLE order_line (
    order_id BIGINT NOT NULL,
    sku VARCHAR(32),
    PRIMARY KEY (order_id, sku),
    FOREIGN KEY (order_id) REFERENCES "order" (id),
    FOREIGN KEY (sku) REFERENCES public.product
);
ALTER TABLE order_line ADD COLUMN discount_cents INT DEFAULT 0;
ALTER TABLE order_line ADD CONSTRAINT fk_extra FOREIGN KEY (sku) REFERENCES public.product (sku);
ALTER TABLE order_line DROP COLUMN discount_cents;
CREATE INDEX idx ON product (sku);
"""


def _scope() -> RevisionScope:
    return RevisionScope(repo_ref="fixture-repo", revision="abc123")


def _by_name(tables: list[TableSchema], name: str) -> TableSchema:
    return next(t for t in tables if t.table_ref.table_name == name)


def test_products_table_shape() -> None:
    """Column types stay as written; PK implies not-null; defaults stay nullable."""
    (product,) = [t for t in parse_ddl(_SCHEMA, "shop") if t.table_ref.table_name == "product"]
    assert [(c.name, c.data_type, c.nullable) for c in product.columns] == [
        ("sku", "VARCHAR(32)", False),
        ("price_cents", "INTEGER", False),
        ("status", "TEXT", True),
        ("meta", "JSONB", True),
        ("created_at", "TIMESTAMP WITH TIME ZONE", True),
    ]
    assert product.primary_key == ("sku",)
    assert product.foreign_keys == ()
    assert product.table_ref.datasource_id == "shop"


def test_inline_and_table_level_keys() -> None:
    """Inline references, table keys, and quoted names all resolve."""
    tables = parse_ddl(_SCHEMA, "shop")
    order = _by_name(tables, "order")
    assert order.primary_key == ("id",)
    assert [(f.columns, f.ref_table, f.ref_columns) for f in order.foreign_keys] == [
        (("sku",), "public.product", ("sku",)),
    ]
    line = _by_name(tables, "order_line")
    assert line.primary_key == ("order_id", "sku")
    assert [(f.columns, f.ref_table, f.ref_columns) for f in line.foreign_keys] == [
        (("order_id",), "order", ("id",)),
        (("sku",), "public.product", ()),
        (("sku",), "public.product", ("sku",)),
    ]
    assert ("discount_cents", "INT", True) in [
        (c.name, c.data_type, c.nullable) for c in line.columns
    ]


def test_comments_indexes_and_drops_ignored() -> None:
    """Non-table statements and dropped columns leave no trace."""
    tables = parse_ddl(_SCHEMA, "shop")
    assert sorted(t.table_ref.table_name for t in tables) == ["order", "order_line", "product"]


def test_qualified_tables_keep_schema_identity() -> None:
    """Same-named qualified tables remain separate static catalog entries."""
    tables = parse_ddl(
        "CREATE TABLE billing.orders (id INT); CREATE TABLE archive.orders (id INT);",
        "shop",
    )
    assert [(table.schema_name, table.table_ref.table_name) for table in tables] == [
        ("billing", "orders"),
        ("archive", "orders"),
    ]


def test_cross_document_merge() -> None:
    """Repeat definitions merge column-first-wins across documents."""
    first = "CREATE TABLE product (sku VARCHAR(32) PRIMARY KEY);"
    second = "ALTER TABLE product ADD COLUMN price_cents INTEGER NOT NULL;"
    result = link_tables(
        CodeTableLinkRequest(
            scope=_scope(),
            ddl_documents=[
                CodeDdlDocument(path="a.sql", text=first),
                CodeDdlDocument(path="b.sql", text=second),
            ],
        )
    )
    (product,) = result.tables
    assert [c.name for c in product.columns] == ["sku", "price_cents"]


def _operation(table: str, operation: DbOperation = DbOperation.SELECT) -> DbOperationRef:
    ref = SymbolRef(scope=_scope(), path="m.py", qualified_name="m.func", kind="function")
    return DbOperationRef(
        symbol_ref=ref,
        table_ref=TableRef(datasource_id="shop", table_name=table),
        operation=operation,
        confidence=OutcomeStatus.RESOLVED,
    )


def test_linking_splits_known_from_unknown() -> None:
    """Catalog membership splits operations; absence never rewrites them."""
    result = link_tables(
        CodeTableLinkRequest(
            scope=_scope(),
            ddl_documents=[CodeDdlDocument(path="schema.sql", text=_SCHEMA)],
            operations=[
                _operation("product"),
                _operation("order"),
                _operation("missing"),
            ],
        )
    )
    assert [op.table_ref.table_name for op in result.linked] == ["product", "order"]
    assert result.unlinked_tables == ["missing"]


def test_matching_ignores_qualifiers_case_and_quotes() -> None:
    """Public.PRODUCT and \"order\" resolve to the same catalog entries."""
    result = link_tables(
        CodeTableLinkRequest(
            scope=_scope(),
            ddl_documents=[CodeDdlDocument(path="schema.sql", text=_SCHEMA)],
            operations=[
                _operation("PUBLIC.PRODUCT"),
                _operation('"order"'),
                _operation("public.Order_Line"),
            ],
        )
    )
    assert [op.table_ref.table_name for op in result.linked] == [
        "PUBLIC.PRODUCT",
        '"order"',
        "public.Order_Line",
    ]
    assert result.unlinked_tables == []


def test_empty_inputs_link_empty() -> None:
    """No DDL means an empty catalog; no operations means nothing to split."""
    assert link_tables(CodeTableLinkRequest(scope=_scope())).tables == []
    result = link_tables(
        CodeTableLinkRequest(
            scope=_scope(),
            ddl_documents=[CodeDdlDocument(path="schema.sql", text=_SCHEMA)],
        )
    )
    assert len(result.tables) == 3
    assert result.linked == [] and result.unlinked_tables == []


def _bound_hub(name: str, columns: tuple[str, ...] = ("id",)) -> TableSchema:
    return TableSchema(
        table_ref=TableRef(datasource_id="shop", table_name=name),
        columns=tuple(ColumnSchema(name=column, data_type="unknown") for column in columns),
        primary_key=("id",) if "id" in columns else (),
        foreign_keys=(),
    )


def test_bindings_merge_under_ddl_precedence() -> None:
    """Synthesized hubs join the catalog; DDL wins every conflict."""
    result = link_tables(
        CodeTableLinkRequest(
            scope=_scope(),
            ddl_documents=[CodeDdlDocument(path="schema.sql", text=_SCHEMA)],
            operations=[_operation("product"), _operation("synth_orders")],
            datasource_id="shop",
            bindings=[
                _bound_hub("product", ("sku", "synthetic_extra")),
                _bound_hub("synth_orders"),
            ],
        )
    )
    product = _by_name(result.tables, "product")
    assert [c.name for c in product.columns] == [
        "sku",
        "price_cents",
        "status",
        "meta",
        "created_at",
    ]
    assert _by_name(result.tables, "synth_orders").primary_key == ("id",)
    assert [op.table_ref.table_name for op in result.linked] == ["product", "synth_orders"]
    assert result.unlinked_tables == []


def test_facts_sql_links_end_to_end() -> None:
    """SQL found by fact resolution validates against the DDL catalog."""
    text = """def reads() -> str:
    return "SELECT sku FROM product WHERE sku = ?"
def writes() -> str:
    return "DELETE FROM archive WHERE sku = ?"
"""
    scope = _scope()
    symbols = parse_source(scope, "queries.py", text).symbols
    facts = resolve_facts([CodeFactsDocument(path="queries.py", text=text)], symbols, scope, "shop")
    assert len(facts.db_operations) == 2
    result = link_tables(
        CodeTableLinkRequest(
            scope=scope,
            ddl_documents=[CodeDdlDocument(path="schema.sql", text=_SCHEMA)],
            operations=facts.db_operations,
        )
    )
    assert [op.table_ref.table_name for op in result.linked] == ["product"]
    assert result.unlinked_tables == ["archive"]


def test_unsupported_ddl_is_reported_without_claiming_support() -> None:
    """The bounded parser exposes operations outside its supported subset."""
    result = link_tables(
        CodeTableLinkRequest(
            scope=_scope(),
            ddl_documents=[
                CodeDdlDocument(
                    path="schema.sql",
                    text="CREATE VIEW billing.orders_view AS SELECT * FROM billing.orders;",
                )
            ],
        )
    )
    assert result.tables == []
    assert result.limitations[0].operation == "CREATE"


def test_service_implements_port() -> None:
    """The builder exposes table linking as a port."""
    _, _, _, links, _, _ = build_code_intelligence_services()
    assert isinstance(links, CodeTableLinkPort)
