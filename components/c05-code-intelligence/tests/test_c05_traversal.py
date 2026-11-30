"""Traversal unit tests: bounded walks, frontier, and hub ranking."""

from __future__ import annotations

from pathlib import Path

from inquest.code_intel import (
    CodeDdlDocument,
    CodeFactsDocument,
    CodeGraphRequest,
    CodeGraphResult,
    CodeTableLinkRequest,
    CodeTraversalPort,
    CodeTraversalRequest,
    DbOperation,
    DbOperationRef,
    OutcomeStatus,
    RevisionScope,
    SymbolRef,
    TableRef,
    TableSchema,
    TraversalDirection,
    build_code_intelligence_services,
    is_link_table,
    link_tables,
    parse_ddl,
    parse_source,
    rank_hubs,
    resolve_facts,
)

_FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "c05"


def _scope() -> RevisionScope:
    return RevisionScope(repo_ref="fixture-repo", revision="abc123")


def _assemble(root: str, suffix: str) -> CodeGraphResult:
    base = _FIXTURES / root
    scope = _scope()
    documents = [
        CodeFactsDocument(path=str(path.relative_to(base)), text=path.read_text())
        for path in sorted(base.rglob(f"*{suffix}"))
    ]
    symbols = []
    for document in documents:
        symbols.extend(parse_source(scope, document.path, document.text).symbols)
    facts = resolve_facts(documents, symbols, scope)
    _, _, graph, _, _, _ = build_code_intelligence_services()
    return graph.assemble(
        CodeGraphRequest(
            scope=scope, symbols=symbols, calls=facts.calls, accesses=facts.field_accesses
        )
    )


def test_forward_walk_reaches_resolved_chain() -> None:
    """Forward traversal visits resolved callees; the entry's callers stay out."""
    shop = _assemble("sample-python", ".py")
    _, _, _, _, traversal, _ = build_code_intelligence_services()
    result = traversal.traverse(
        CodeTraversalRequest(scope=_scope(), entry_points=["shop.service.checkout"], graphs=[shop])
    )
    visited = {node.ref.qualified_name for node in result.visited}
    assert visited == {
        "shop.service.checkout",
        "shop.service.PricingService",
        "shop.store.ProductStore.find",
        "shop.models.Product.total",
    }
    assert result.missing == []
    assert "shop.cli.main" not in visited


def test_unresolved_calls_surface_as_frontier() -> None:
    """Calls with no target are reported, never silently dropped."""
    shop = _assemble("sample-python", ".py")
    _, _, _, _, traversal, _ = build_code_intelligence_services()
    result = traversal.traverse(
        CodeTraversalRequest(scope=_scope(), entry_points=["shop.service.checkout"], graphs=[shop])
    )
    assert {edge.display for edge in result.frontier} == {
        "KeyError",
        "ValueError",
        "product.status.is_buyable",
        "PricingService().with_tax",
        "self._rows.get",
    }
    assert all(edge.target is None for edge in result.frontier)


def test_reverse_walk_reaches_callers_and_class() -> None:
    """Reverse traversal visits callers, the containing class, and its constructors."""
    shop = _assemble("sample-python", ".py")
    _, _, _, _, traversal, _ = build_code_intelligence_services()
    result = traversal.traverse(
        CodeTraversalRequest(
            scope=_scope(),
            entry_points=["shop.models.Product.total"],
            graphs=[shop],
            direction=TraversalDirection.REVERSE,
        )
    )
    visited = {node.ref.qualified_name for node in result.visited}
    assert {
        "shop.models.Product.total",
        "shop.service.checkout",
        "shop.models.Product",
        "shop.store.load_catalog",
        "shop.cli.main",
    } <= visited


def test_missing_entries_are_reported() -> None:
    """Unknown entry points land in missing instead of failing the walk."""
    shop = _assemble("sample-python", ".py")
    _, _, _, _, traversal, _ = build_code_intelligence_services()
    result = traversal.traverse(
        CodeTraversalRequest(scope=_scope(), entry_points=["nope.missing"], graphs=[shop])
    )
    assert result.missing == ["nope.missing"]
    assert result.visited == [] and result.edges == []


def test_depth_bound_stops_expansion() -> None:
    """max_depth=0 visits the entry alone; reverse depth 1 stops before callers."""
    shop = _assemble("sample-python", ".py")
    _, _, _, _, traversal, _ = build_code_intelligence_services()
    result = traversal.traverse(
        CodeTraversalRequest(
            scope=_scope(), entry_points=["shop.service.checkout"], graphs=[shop], max_depth=0
        )
    )
    assert {node.ref.qualified_name for node in result.visited} == {"shop.service.checkout"}
    assert result.edges == []
    reverse = traversal.traverse(
        CodeTraversalRequest(
            scope=_scope(),
            entry_points=["shop.models.Product.total"],
            graphs=[shop],
            direction=TraversalDirection.REVERSE,
            max_depth=1,
        )
    )
    reverse_visited = {node.ref.qualified_name for node in reverse.visited}
    assert "shop.service.checkout" in reverse_visited
    assert "shop.cli.main" not in reverse_visited


def test_node_cap_truncates_deterministically() -> None:
    """max_nodes stops the walk; repeated runs agree."""
    shop = _assemble("sample-python", ".py")
    _, _, _, _, traversal, _ = build_code_intelligence_services()
    first = traversal.traverse(
        CodeTraversalRequest(
            scope=_scope(), entry_points=["shop.service.checkout"], graphs=[shop], max_nodes=2
        )
    )
    second = traversal.traverse(
        CodeTraversalRequest(
            scope=_scope(), entry_points=["shop.service.checkout"], graphs=[shop], max_nodes=2
        )
    )
    assert len(first.visited) == 2
    assert [n.ref.qualified_name for n in first.visited] == [
        n.ref.qualified_name for n in second.visited
    ]


def test_walk_crosses_repos_in_one_scope() -> None:
    """Two roots under one scope link when one imports the other's names."""
    scope = _scope()
    lib = "class Catalog:\n    def price(self, sku: str) -> int:\n        return 1\n"
    app = (
        "from lib.catalog import Catalog\n"
        "def checkout(sku: str) -> int:\n"
        "    catalog = Catalog()\n"
        "    return catalog.price(sku)\n"
    )
    documents = [
        CodeFactsDocument(path="lib/catalog.py", text=lib),
        CodeFactsDocument(path="app/service.py", text=app),
    ]
    symbols = []
    for document in documents:
        symbols.extend(parse_source(scope, document.path, document.text).symbols)
    facts = resolve_facts(documents, symbols, scope)
    _, _, graph, _, _, _ = build_code_intelligence_services()
    merged = graph.assemble(
        CodeGraphRequest(scope=scope, symbols=symbols, calls=facts.calls, accesses=[])
    )
    _, _, _, _, traversal, _ = build_code_intelligence_services()
    result = traversal.traverse(
        CodeTraversalRequest(scope=scope, entry_points=["app.service.checkout"], graphs=[merged])
    )
    visited = {node.ref.qualified_name for node in result.visited}
    assert visited == {"app.service.checkout", "lib.catalog.Catalog", "lib.catalog.Catalog.price"}


def test_service_implements_port() -> None:
    """The builder exposes traversal as a port."""
    _, _, _, _, traversal, _ = build_code_intelligence_services()
    assert isinstance(traversal, CodeTraversalPort)


_HUB_DDL = """
CREATE TABLE author (id BIGINT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE product (
    sku VARCHAR(32) PRIMARY KEY,
    author_id BIGINT NOT NULL REFERENCES author (id),
    price_cents INT NOT NULL
);
CREATE TABLE author_product (
    author_id BIGINT NOT NULL REFERENCES author (id),
    sku VARCHAR(32) NOT NULL REFERENCES product (sku),
    PRIMARY KEY (author_id, sku)
);
"""


def _hub_fixture() -> tuple[list[TableSchema], list[DbOperationRef]]:
    scope = _scope()
    tables = parse_ddl(_HUB_DDL, "shop")

    def op(table: str, count: int) -> list[DbOperationRef]:
        return [
            DbOperationRef(
                symbol_ref=SymbolRef(
                    scope=scope, path="m.py", qualified_name="m.func", kind="function"
                ),
                table_ref=TableRef(datasource_id="shop", table_name=table),
                operation=DbOperation.SELECT,
                confidence=OutcomeStatus.RESOLVED,
            )
            for _ in range(count)
        ]

    operations = op("product", 3) + op("author", 1) + op("author_product", 1)
    return tables, operations


def test_hubs_rank_by_code_and_topology() -> None:
    """Fan-in plus half fan-out orders tables; names break ties."""
    tables, operations = _hub_fixture()
    ranked = rank_hubs(tables, operations)
    assert [(h.table.table_name, h.score) for h in ranked] == [
        ("product", 4.5),
        ("author", 3.0),
        ("author_product", 1.0),
    ]
    assert [h.fan_in for h in ranked] == [4, 3, 1]
    assert all(h.dormant is False for h in ranked)


def test_junction_tables_are_demoted() -> None:
    """Keys-only tables with two foreign keys score half as hubs."""
    tables, _ = _hub_fixture()
    junction = next(t for t in tables if t.table_ref.table_name == "author_product")
    assert is_link_table(junction) is True
    assert is_link_table(next(t for t in tables if t.table_ref.table_name == "product")) is False
    ranked = rank_hubs(tables, [])
    assert ranked[-1].table.table_name == "author_product"
    assert ranked[-1].is_link_table is True


def test_ranking_ignores_unknown_tables() -> None:
    """Operations on undeclared tables never invent catalog entries."""
    tables, operations = _hub_fixture()
    scope = _scope()
    operations = [
        *operations,
        DbOperationRef(
            symbol_ref=SymbolRef(
                scope=scope, path="m.py", qualified_name="m.func", kind="function"
            ),
            table_ref=TableRef(datasource_id="shop", table_name="ghost"),
            operation=DbOperation.SELECT,
            confidence=OutcomeStatus.RESOLVED,
        ),
    ]
    assert [h.table.table_name for h in rank_hubs(tables, operations)] == [
        "product",
        "author",
        "author_product",
    ]


def test_ranking_empty_is_empty() -> None:
    """No tables in, no hubs out."""
    assert rank_hubs([], []) == []


def test_bare_operation_does_not_guess_between_schemas() -> None:
    """A bare static operation stays unlinked when schemas collide."""
    operation = DbOperationRef(
        symbol_ref=SymbolRef(scope=_scope(), path="m.py", qualified_name="m.func", kind="function"),
        table_ref=TableRef(datasource_id="shop", table_name="orders"),
        operation=DbOperation.SELECT,
        confidence=OutcomeStatus.RESOLVED,
    )
    result = link_tables(
        CodeTableLinkRequest(
            scope=_scope(),
            ddl_documents=[
                CodeDdlDocument(
                    path="schemas.sql",
                    text=(
                        "CREATE TABLE billing.orders (id INT);"
                        " CREATE TABLE archive.orders (id INT);"
                    ),
                )
            ],
            operations=[operation],
        )
    )
    assert result.linked == []
    assert result.unlinked_tables == ["orders"]


def test_links_feed_ranking_end_to_end() -> None:
    """The link step output plugs directly into hub ranking."""
    scope = _scope()
    query = 'def f() -> str:\n    return "SELECT sku FROM product"\n'
    facts = resolve_facts(
        [CodeFactsDocument(path="q.py", text=query)],
        parse_source(scope, "q.py", query).symbols,
        scope,
        "shop",
    )
    linked = link_tables(
        CodeTableLinkRequest(scope=scope, ddl_documents=[], operations=facts.db_operations)
    )
    assert linked.linked == [] and linked.unlinked_tables == ["product"]
    linked = link_tables(
        CodeTableLinkRequest(
            scope=scope,
            ddl_documents=[CodeDdlDocument(path="schema.sql", text=_HUB_DDL)],
            operations=facts.db_operations,
        )
    )
    ranked = rank_hubs(linked.tables, linked.linked)
    assert ranked[0].table.table_name == "product"
