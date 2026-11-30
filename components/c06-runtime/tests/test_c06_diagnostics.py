"""C06 diagnostic planning tests: templates, guardrails, dependencies, catalog matching."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr

from inquest.code_intel.facts import CodeFactsRequest, CodeFactsResult, CodeFactsService
from inquest.code_intel.model import (
    ColumnSchema,
    DbOperation,
    DbOperationRef,
    ForeignKeyRef,
    OutcomeStatus,
    RevisionScope,
    SymbolRef,
    TableRef,
    TableSchema,
)
from inquest.runtime.checkout import CheckoutCorpus
from inquest.runtime.config import DiagnosticQueryConfig
from inquest.runtime.db import (
    DatabaseCatalogRequest,
    DatabaseCatalogResult,
    DatabaseDialect,
    DatasourceRef,
)
from inquest.runtime.diagnostics import (
    DiagnosticQuestion,
    DiagnosticRunner,
    PlannedQueryError,
    PlanReason,
    _tables_in_sql,
    build_final,
    build_template,
    plan_queries,
    template_hash,
    validate_select_only,
)
from inquest.runtime.querybank import DependencyEnvelope, TableDependency
from tests.doubles import ScriptedCatalog, ScriptedQueryBank
from tests.doubles.grant_ports import AllowAllGrants
from tests.doubles.mcp_ports import ScriptedMcpQuery


def _scope() -> RevisionScope:
    return RevisionScope(repo_ref="shopboot", revision="rev-1")


def _ref(name: str) -> SymbolRef:
    return SymbolRef(
        scope=_scope(),
        path="src/Controller.java",
        qualified_name=name,
        kind="method",
    )


def _catalog() -> list[TableSchema]:
    col = lambda *names: tuple(ColumnSchema(name=n, data_type="INTEGER") for n in names)  # noqa: E731
    return [
        TableSchema(
            table_ref=TableRef(datasource_id="shop", table_name="product"),
            columns=col("id", "offer_id"),
            primary_key=("id",),
            foreign_keys=(),
        ),
        TableSchema(
            table_ref=TableRef(datasource_id="shop", table_name="orders"),
            columns=col("id", "product_id", "offer_id"),
            primary_key=("id",),
            foreign_keys=(
                ForeignKeyRef(columns=("product_id",), ref_table="product", ref_columns=("id",)),
            ),
        ),
    ]


def _op(table: str) -> DbOperationRef:
    return DbOperationRef(
        symbol_ref=_ref(f"shop.Controller#{table}"),
        table_ref=TableRef(datasource_id="shop", table_name=table),
        operation=DbOperation.SELECT,
        confidence=OutcomeStatus.RESOLVED,
    )


def test_pk_lookup_uses_numeric_term_and_column() -> None:
    """A name-matched column plus a numeric term plans a point lookup."""
    plans = plan_queries(("offer", "28000"), (), _catalog(), row_limit=50)
    assert len(plans) == 2
    first = plans[0]
    assert first.kind is PlanReason.PK_LOOKUP
    assert first.limit == 50
    template = build_template(first, {t.table_ref.table_name: t for t in _catalog()})
    assert "?" in template and "28000" not in template
    assert first.params == (28000,)


def test_final_renders_per_dialect_without_hand_interpolation() -> None:
    """Postgres gets LIMIT; Oracle gets FETCH FIRST — both with quoted literals."""
    catalog = {t.table_ref.table_name: t for t in _catalog()}
    plans = plan_queries(("offer", "28000"), (), _catalog(), row_limit=50)
    pg = build_final(plans[0], catalog, "postgresql")
    ora = build_final(plans[0], catalog, "oracle")
    assert "LIMIT 50" in pg
    assert "FETCH FIRST 50 ROWS ONLY" in ora
    assert "28000" in pg and "28000" in ora
    assert "?" not in pg and "?" not in ora


def test_touchpoint_scoped_by_terms() -> None:
    """Touched tables join only when the terms name them; typos match nothing."""
    catalog = _catalog()
    plans = plan_queries(("orders",), (_op("orders"), _op("product")), catalog)
    assert [p.table for p in plans] == ["orders"]
    assert plan_queries(("orderss",), (_op("orders"),), catalog) == []
    assert plan_queries(("",), (), catalog) == []


def test_empty_query_plans_nothing() -> None:
    """No terms means no diagnostic question — the family reports empty."""
    assert plan_queries((), (), _catalog()) == []
    assert plan_queries((), (_op("orders"),), _catalog()) == []


def test_fk_join_template_links_parent() -> None:
    """A join edge renders one INNER JOIN with allowlisted columns."""
    catalog = {t.table_ref.table_name: t for t in _catalog()}
    plans = plan_queries(("productx",), (), _catalog())
    assert plans == []
    from inquest.runtime.diagnostics import PlannedJoin, PlannedQuery

    plan = PlannedQuery(
        kind=PlanReason.FK_JOIN,
        table="orders",
        columns=("id", "offer_id"),
        joins=(PlannedJoin(table="product", left_column="product_id", right_column="id"),),
        limit=10,
    )
    text = build_template(plan, catalog)
    assert "JOIN" in text and "product" in text


def test_template_hash_stable_and_value_free() -> None:
    """Same shape hashes equal; values never enter the id."""
    catalog = {t.table_ref.table_name: t for t in _catalog()}
    plans = plan_queries(("offer", "28000"), (), _catalog())
    other = plan_queries(("offer", "99999"), (), _catalog())
    template = build_template(plans[0], catalog)
    assert template_hash(template, plans[0].tables, "postgresql") == template_hash(
        build_template(other[0], catalog), other[0].tables, "postgresql"
    )
    assert "28000" not in template and "99999" not in build_template(other[0], catalog)


def test_validate_select_only_matrix() -> None:
    """Reads pass; writes, multi-statements, and locks refuse."""
    validate_select_only("SELECT id FROM orders WHERE offer_id = 28000")
    validate_select_only("WITH recent AS (SELECT 1) SELECT * FROM recent")
    validate_select_only("SELECT * FROM orders; -- trailing")
    for bad in [
        "INSERT INTO orders VALUES (1)",
        "SELECT 1; SELECT 2",
        "SELECT * FROM orders FOR UPDATE",
        "",
        "DROP TABLE orders",
        "EXECUTE foo",
    ]:
        with pytest.raises(PlannedQueryError):
            validate_select_only(bad)


def test_tables_in_sql_extracts_from_and_join() -> None:
    """FROM/JOIN identifiers come out in order, deduped, case-preserved."""
    assert _tables_in_sql("SELECT a FROM orders JOIN product ON x = y") == ("orders", "product")
    assert _tables_in_sql("select * from Orderss where id = 1") == ("Orderss",)
    assert _tables_in_sql("SELECT 1") == ()
    assert _tables_in_sql("SELECT '-- not a table' FROM real_table") == ("real_table",)


class _EmptyCatalog:
    """Catalog fake returning no tables. Structural match for the port."""

    async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
        _ = request
        return DatabaseCatalogResult(
            tables=(),
            dialect=DatabaseDialect.POSTGRESQL,
            reflected_at=datetime.now(UTC),
        )


def _runner(**overrides: object) -> DiagnosticRunner:
    fields: dict[str, object] = {
        "grants": AllowAllGrants(),
        "catalog": _EmptyCatalog(),
        "code_facts": CodeFactsService(),
        "mcp_ports": {"shop": ScriptedMcpQuery({"a": 1})},
        "mcp_server_names": {"shop": "fake"},
        "bank": ScriptedQueryBank(),
        "config": DiagnosticQueryConfig(timeout_s=10.0, max_attempts=3),
    }
    fields.update(overrides)
    return DiagnosticRunner(**fields)  # type: ignore[arg-type]


def _question(**overrides: object) -> DiagnosticQuestion:
    fields: dict[str, object] = {
        "tenant_id": "t",
        "datasource_id": "shop",
        "query_terms": ("orders",),
    }
    fields.update(overrides)
    return DiagnosticQuestion(**fields)  # type: ignore[arg-type]


def _source(name: str = "shop") -> DatasourceRef:
    return DatasourceRef(
        datasource_id=name,
        dialect=DatabaseDialect.POSTGRESQL,
        dsn=SecretStr("postgresql+asyncpg://u:p@localhost/db"),
    )


def _runner_with(
    catalog_tables: list[TableSchema],
    mcp_rows: tuple[dict[str, object], ...],
    touchpoints: tuple[DbOperationRef, ...] = (),
) -> DiagnosticRunner:
    from tests.doubles.catalog_ports import ScriptedCatalog

    return DiagnosticRunner(
        AllowAllGrants(),
        ScriptedCatalog(*catalog_tables),
        CodeFactsService(),
        {"shop": ScriptedMcpQuery(*mcp_rows)},
        {"shop": "fake"},
        ScriptedQueryBank(),
        DiagnosticQueryConfig(timeout_s=10.0, max_attempts=1),
    )


def _ask_one(
    runner: DiagnosticRunner,
    touchpoints: tuple[DbOperationRef, ...],
    terms: tuple[str, ...] = ("orders",),
) -> tuple[object, ...]:
    result = asyncio.run(
        runner.ask(
            _question(query_terms=terms, touchpoints=touchpoints),
            corpus=CheckoutCorpus(),
            scope=_scope(),
            sources=[_source()],
            row_limit=10,
        )
    )
    return tuple((row.ref, row.snippet) for row in result.rows)


def test_dedupe_rows_drops_exact_dupes_keeps_new_columns() -> None:
    """Same ref plus identical snippet drops; new columns survive."""
    from inquest.runtime.diagnostics import DiagnosticRow, _dedupe_rows

    seen: set[tuple[str, str, str]] = set()
    first = _dedupe_rows(
        [
            DiagnosticRow(datasource_id="shop", ref="orders:1", snippet="a"),
            DiagnosticRow(datasource_id="shop", ref="orders:1", snippet="a"),
            DiagnosticRow(datasource_id="shop", ref="orders:1", snippet="b"),
        ],
        seen,
    )
    assert [(row.ref, row.snippet) for row in first] == [("orders:1", "a"), ("orders:1", "b")]
    other = _dedupe_rows([DiagnosticRow(datasource_id="other", ref="orders:1", snippet="a")], seen)
    assert len(other) == 1


def test_ask_dedupes_identical_rows_within_one_pull() -> None:
    """Duplicate rows from one MCP response gather once, not twice."""
    runner = _runner_with(_catalog(), ({"id": 1, "offer_id": 2}, {"id": 1, "offer_id": 2}))
    refs = _ask_one(runner, (_op("orders"),))
    assert len(refs) == len(set(refs))
    assert refs, "expected at least one gathered row"


def test_timeout_budget_scales_with_source_count() -> None:
    """One source keeps the old deadline; N sources scale the per-source loop."""
    runner = _runner()
    assert runner.timeout_budget_s == 10.0 * 3 + 60.0
    assert runner.timeout_budget_for(1) == runner.timeout_budget_s
    assert runner.timeout_budget_for(0) == runner.timeout_budget_s
    assert runner.timeout_budget_for(3) == 10.0 * 3 * 3 + 60.0


def _namespaced_table(datasource_id: str, table_name: str) -> TableSchema:
    return TableSchema(
        table_ref=TableRef(datasource_id=datasource_id, table_name=table_name),
        columns=(ColumnSchema(name="id", data_type="INTEGER"),),
        primary_key=("id",),
        foreign_keys=(),
    )


def _namespaced_op(datasource_id: str, table_name: str) -> DbOperationRef:
    return DbOperationRef(
        symbol_ref=_ref(f"{datasource_id}.Controller#{table_name}"),
        table_ref=TableRef(datasource_id=datasource_id, table_name=table_name),
        operation=DbOperation.SELECT,
        confidence=OutcomeStatus.RESOLVED,
    )


def test_touchpoints_resolve_per_source_namespace() -> None:
    """Two namespaces with disjoint tables both contribute rows, not just the first."""

    class _RecordingFacts:
        def __init__(self) -> None:
            self.seen: list[str] = []

        def resolve(self, request: CodeFactsRequest) -> CodeFactsResult:
            self.seen.append(request.datasource_id)
            table = "alpha" if request.datasource_id == "a" else "beta"
            return CodeFactsResult(db_operations=[_namespaced_op(request.datasource_id, table)])

    class _SplitCatalog:
        async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
            table = "alpha" if request.source.datasource_id == "a" else "beta"
            return DatabaseCatalogResult(
                tables=(_namespaced_table(request.source.datasource_id, table),),
                dialect=DatabaseDialect.POSTGRESQL,
                reflected_at=datetime.now(UTC),
            )

    def _source(datasource_id: str) -> DatasourceRef:
        return DatasourceRef(
            datasource_id=datasource_id,
            dialect=DatabaseDialect.POSTGRESQL,
            dsn=SecretStr("postgresql+asyncpg://u:p@localhost/db"),
        )

    facts = _RecordingFacts()
    runner = DiagnosticRunner(
        AllowAllGrants(),
        _SplitCatalog(),
        facts,
        {"a": ScriptedMcpQuery({"a": 1}), "b": ScriptedMcpQuery({"b": 2})},
        {"a": "fake-a", "b": "fake-b"},
        ScriptedQueryBank(),
        DiagnosticQueryConfig(timeout_s=10.0, max_attempts=1),
    )
    sources = [_source("a"), _source("b")]

    async def scenario() -> tuple[tuple[str, ...], list[str]]:
        result = await runner.ask(
            DiagnosticQuestion(tenant_id="t", datasource_id="a", query_terms=("alpha", "beta")),
            corpus=CheckoutCorpus(),
            scope=_scope(),
            sources=sources,
            row_limit=10,
        )
        return tuple(row.ref for row in result.rows), facts.seen

    refs, seen = asyncio.run(scenario())
    assert seen == ["a", "b"]
    assert any(ref.startswith("alpha") for ref in refs)
    assert any(ref.startswith("beta") for ref in refs)


def test_match_qualified_table_pins_schema_and_splits_dotted() -> None:
    """Bare names resolve on a schema-less catalog; any schema qualifier misses."""
    from inquest.runtime.diagnostics import _match_qualified_table, _qualified_table_index

    catalog = _catalog()
    index = _qualified_table_index(catalog)
    assert _match_qualified_table(index, None, "orders") is not None
    assert _match_qualified_table(index, None, "ORDERS") is not None
    assert _match_qualified_table(index, None, "missing") is None
    # No schema owns these tables, so every qualifier misses — never another
    # schema's table by fallback.
    assert _match_qualified_table(index, "shop", "orders") is None
    assert _match_qualified_table(index, None, "shop.orders") is None


def test_match_qualified_table_rejects_ambiguous_bare_names() -> None:
    """Same bare name in two schemas resolves to nothing without a qualifier."""
    from inquest.code_intel.model import TableRef
    from inquest.runtime.diagnostics import _match_qualified_table, _qualified_table_index

    left = TableSchema(
        table_ref=TableRef(datasource_id="shop", schema_name="billing", table_name="orders"),
        columns=(),
        primary_key=(),
        foreign_keys=(),
    )
    right = left.model_copy(
        update={
            "table_ref": TableRef(datasource_id="shop", schema_name="audit", table_name="orders")
        }
    )
    index = _qualified_table_index([left, right])
    assert _match_qualified_table(index, None, "orders") is None
    assert _match_qualified_table(index, "billing", "orders") is left
    assert _match_qualified_table(index, None, "billing.orders") is left
    assert _match_qualified_table(index, "BILLING", "ORDERS") is left


def test_touchpoint_with_schema_resolves_pinned_table() -> None:
    """A schema-carrying touchpoint resolves first despite an ambiguous bare name."""
    from inquest.code_intel.model import TableRef
    from inquest.runtime.diagnostics import _candidate_tables

    left = TableSchema(
        table_ref=TableRef(datasource_id="shop", schema_name="billing", table_name="orders"),
        columns=(),
        primary_key=(),
        foreign_keys=(),
    )
    right = left.model_copy(
        update={
            "table_ref": TableRef(datasource_id="shop", schema_name="audit", table_name="orders")
        }
    )
    op = _namespaced_op("shop", "orders").model_copy(
        update={
            "table_ref": TableRef(datasource_id="shop", schema_name="billing", table_name="orders")
        }
    )
    found = _candidate_tables(("orders",), (op,), [left, right])
    assert found[0].table_ref.schema_name == "billing"


def test_inline_gate_names_missing_tables_on_stale_template() -> None:
    """A changed hash with an unresolvable table refuses naming the table."""
    from inquest.runtime.diagnostics import build_template, plan_queries, template_hash
    from inquest.runtime.querybank import SavedQuery

    catalog = _catalog()
    touchpoints = (_namespaced_op("shop", "orders"),)
    plans = plan_queries(("orders",), touchpoints, catalog)
    assert plans, "expected the orders plan to exist"
    plan = plans[0]
    index = {t.table_ref.table_name: t for t in catalog}
    query_id = template_hash(build_template(plan, index), plan.tables, "postgresql")
    bank = ScriptedQueryBank(
        SavedQuery(
            id=query_id,
            tenant_id="t",
            template="SELECT 1",
            dependencies=DependencyEnvelope(
                tables=(TableDependency(table=TableRef(datasource_id="shop", table_name="ghost")),),
                reason=PlanReason.PK_LOOKUP,
                dialect=DatabaseDialect.POSTGRESQL,
            ),
            dialect=DatabaseDialect.POSTGRESQL,
            reason=PlanReason.PK_LOOKUP,
            created=datetime.now(UTC),
        )
    )
    runner = DiagnosticRunner(
        AllowAllGrants(),
        ScriptedCatalog(*catalog),
        CodeFactsService(),
        {"shop": ScriptedMcpQuery({"a": 1})},
        {"shop": "fake"},
        bank,
        DiagnosticQueryConfig(timeout_s=10.0, max_attempts=1),
    )
    with pytest.raises(PlannedQueryError, match="ghost"):
        asyncio.run(
            runner.ask(
                _question(query_terms=("orders",), touchpoints=touchpoints),
                corpus=CheckoutCorpus(),
                scope=_scope(),
                sources=[_source()],
                row_limit=10,
            )
        )


def test_inline_gate_proceeds_when_changed_hash_resolves() -> None:
    """A changed hash with all tables resolvable runs and rewrites the hash."""
    from inquest.runtime.diagnostics import build_template, plan_queries, template_hash
    from inquest.runtime.querybank import SavedQuery

    catalog = _catalog()
    touchpoints = (_namespaced_op("shop", "orders"),)
    plans = plan_queries(("orders",), touchpoints, catalog)
    assert plans, "expected the orders plan to exist"
    plan = plans[0]
    index = {t.table_ref.table_name: t for t in catalog}
    query_id = template_hash(build_template(plan, index), plan.tables, "postgresql")
    bank = ScriptedQueryBank(
        SavedQuery(
            id=query_id,
            tenant_id="t",
            template="SELECT 1",
            dependencies=DependencyEnvelope(
                tables=(
                    TableDependency(table=TableRef(datasource_id="shop", table_name="orders")),
                ),
                reason=PlanReason.PK_LOOKUP,
                dialect=DatabaseDialect.POSTGRESQL,
            ),
            dialect=DatabaseDialect.POSTGRESQL,
            reason=PlanReason.PK_LOOKUP,
            created=datetime.now(UTC),
        )
    )
    runner = DiagnosticRunner(
        AllowAllGrants(),
        ScriptedCatalog(*catalog),
        CodeFactsService(),
        {"shop": ScriptedMcpQuery({"a": 1})},
        {"shop": "fake"},
        bank,
        DiagnosticQueryConfig(timeout_s=10.0, max_attempts=1),
    )
    asyncio.run(
        runner.ask(
            _question(query_terms=("orders",), touchpoints=touchpoints),
            corpus=CheckoutCorpus(),
            scope=_scope(),
            sources=[_source()],
            row_limit=10,
        )
    )
    stored = bank.get("t", query_id)
    assert stored is not None
    assert stored.dependencies.tables[0].table.table_name == "orders"


def _schema_catalog() -> list[TableSchema]:
    def table(schema: str, name: str) -> TableSchema:
        return TableSchema(
            table_ref=TableRef(datasource_id="shop", schema_name=schema, table_name=name),
            columns=(ColumnSchema(name="id", data_type="INTEGER"),),
            primary_key=("id",),
            foreign_keys=(),
        )

    # Single schema on purpose: the grant gate is under test here, and a
    # same-named second schema would make every bare plan ambiguous by design.
    return [table("billing", "orders")]


def _schema_op(schema: str, name: str) -> DbOperationRef:
    return DbOperationRef(
        symbol_ref=_ref(f"shop.Controller#{name}"),
        table_ref=TableRef(datasource_id="shop", schema_name=schema, table_name=name),
        operation=DbOperation.SELECT,
        confidence=OutcomeStatus.RESOLVED,
    )


class _QualifiedOnlyGrants:
    """GrantPort fake admitting exactly the resources it is given."""

    def __init__(self, *allowed: str) -> None:
        self._allowed = set(allowed)

    def check(self, tenant_id: str, capability: str, datasource_id: str, resource: str) -> object:
        from inquest.profiles.grants import GrantReason, GrantVerdict

        _ = (tenant_id, capability, datasource_id)
        if resource in self._allowed:
            return GrantVerdict(allow=True, reason=GrantReason.ALLOWED)
        return GrantVerdict(allow=False, reason=GrantReason.NO_MATCH)


def _schema_runner(grants: object, catalog: list[TableSchema]) -> DiagnosticRunner:
    return DiagnosticRunner(
        grants,  # type: ignore[arg-type]
        ScriptedCatalog(*catalog),
        CodeFactsService(),
        {"shop": ScriptedMcpQuery({"id": 1})},
        {"shop": "fake"},
        ScriptedQueryBank(),
        DiagnosticQueryConfig(timeout_s=10.0, max_attempts=1),
    )


def test_gate_admits_qualified_grant_for_resolved_schema() -> None:
    """A schema-scoped grant admits its table through the qualified gate."""
    runner = _schema_runner(_QualifiedOnlyGrants("billing.orders"), _schema_catalog())
    result = asyncio.run(
        runner.ask(
            _question(query_terms=("orders",), touchpoints=(_schema_op("billing", "orders"),)),
            corpus=CheckoutCorpus(),
            scope=_scope(),
            sources=[_source()],
            row_limit=10,
        )
    )
    assert len(result.rows) > 0


def test_gate_falls_back_to_bare_grant() -> None:
    """Legacy bare grants still admit schema-qualified tables in diagnostics."""
    runner = _schema_runner(_QualifiedOnlyGrants("orders"), _schema_catalog())
    result = asyncio.run(
        runner.ask(
            _question(query_terms=("orders",), touchpoints=(_schema_op("billing", "orders"),)),
            corpus=CheckoutCorpus(),
            scope=_scope(),
            sources=[_source()],
            row_limit=10,
        )
    )
    assert len(result.rows) > 0


def test_gate_refuses_ungranted_schema() -> None:
    """No matching grant form refuses closed with the bare plan name."""
    from inquest.runtime.db import DatasourceRefusedError

    runner = _schema_runner(_QualifiedOnlyGrants("audit.orders"), _schema_catalog())
    with pytest.raises(DatasourceRefusedError, match="orders"):
        asyncio.run(
            runner.ask(
                _question(query_terms=("orders",), touchpoints=(_schema_op("billing", "orders"),)),
                corpus=CheckoutCorpus(),
                scope=_scope(),
                sources=[_source()],
                row_limit=10,
            )
        )


def _dated_catalog() -> list[TableSchema]:
    """Temporal tables: a windowed pair, a lone effective column, a sender trap."""

    def cols(*specs: tuple[str, str]) -> tuple[ColumnSchema, ...]:
        return tuple(ColumnSchema(name=name, data_type=kind) for name, kind in specs)

    return [
        TableSchema(
            table_ref=TableRef(datasource_id="shop", table_name="events"),
            columns=cols(
                ("id", "INTEGER"),
                ("started_at", "TIMESTAMP"),
                ("ended_at", "TIMESTAMP"),
                ("level", "INTEGER"),
                ("title", "TEXT"),
            ),
            primary_key=("id",),
            foreign_keys=(),
        ),
        TableSchema(
            table_ref=TableRef(datasource_id="shop", table_name="versions"),
            columns=cols(("id", "INTEGER"), ("efftv_dt", "DATE")),
            primary_key=("id",),
            foreign_keys=(),
        ),
        TableSchema(
            table_ref=TableRef(datasource_id="shop", table_name="senders"),
            columns=cols(("id", "INTEGER"), ("sender", "TEXT"), ("created", "DATE")),
            primary_key=("id",),
            foreign_keys=(),
        ),
    ]


def _dated_index() -> dict[str, TableSchema]:
    return {table.table_ref.table_name: table for table in _dated_catalog()}


def test_window_plan_pairs_start_end_with_open_null_arm() -> None:
    """A start/end pair plans one shaped window; values stay bound, never inlined."""
    plans = plan_queries(("2024-05-01",), (_op("events"),), _dated_catalog())
    window = next(plan for plan in plans if plan.kind is PlanReason.WINDOW)
    assert window.table == "events"
    assert window.limit == 100
    template = build_template(window, _dated_index())
    assert "started_at" in template and "ended_at" in template
    assert "IS NULL" in template and "?" in template
    assert "2024-05-01" not in template
    assert window.params == ("2024-05-01", "2024-05-01")


def test_max_effective_orders_anchor_descending_with_limit_one() -> None:
    """A lone effective column plans latest-at-or-before with a top-one cap."""
    plans = plan_queries(("2024-05-01",), (_op("versions"),), _dated_catalog())
    best = next(
        plan for plan in plans if plan.kind is PlanReason.MAX_EFFECTIVE and plan.table == "versions"
    )
    assert best.order_by == ("efftv_dt",)
    assert best.order_desc is True
    assert best.limit == 1
    assert best.filters[0].op == "lte"


def test_max_level_orders_winner_first() -> None:
    """Level plus anchor plans winner-first; without a level column it refuses."""
    plans = plan_queries(("2024-05-01",), (_op("events"),), _dated_catalog())
    winner = next(plan for plan in plans if plan.kind is PlanReason.MAX_LEVEL)
    assert winner.order_by == ("level", "started_at")
    assert winner.order_desc is True
    assert winner.limit == 1
    versioned = plan_queries(("2024-05-01",), (_op("versions"),), _dated_catalog())
    assert [
        plan for plan in versioned if plan.kind is PlanReason.MAX_LEVEL and plan.table == "versions"
    ] == []


def test_sender_is_not_an_end_column() -> None:
    """Token-exact role matching keeps 'sender' out of the window business."""
    solo = [table for table in _dated_catalog() if table.table_ref.table_name == "senders"]
    plans = plan_queries(("2024-05-01",), (), solo)
    assert [plan.kind for plan in plans] == [PlanReason.MAX_EFFECTIVE]
    assert plans[0].filters[0].column == "created"


def test_level_without_date_gets_no_temporal_plan() -> None:
    """Temporal plans anchor on an explicit incident date, never on vibes."""
    plans = plan_queries(("events", "5"), (_op("events"),), _dated_catalog())
    assert [plan.kind for plan in plans] == [PlanReason.PK_LOOKUP]
    assert plans[0].filters[0] is not None and plans[0].filters[0].value == 5


def test_range_and_comparison_syntax_binds_named_columns() -> None:
    """col:range, col:comparison, and bare ranges all ride the allowlist."""
    catalog = {table.table_ref.table_name: table for table in _catalog()}
    between = plan_queries(("id:10..20",), (_op("product"),), _catalog())
    assert between[0].kind is PlanReason.PK_LOOKUP
    assert between[0].filters[0].op == "between"
    assert between[0].filters[0].value == (10, 20)
    template = build_template(between[0], catalog)
    assert "BETWEEN ? AND ?" in template
    assert between[0].params == (10, 20)
    greater = plan_queries(("offer_id:>100",), (_op("product"),), _catalog())
    assert greater[0].filters[0].op == "gt"
    assert greater[0].filters[0].value == 100
    bare = plan_queries(("<5",), (_op("product"),), _catalog())
    assert bare[0].filters[0].column == "id"
    assert bare[0].filters[0].op == "lt"
    listed = plan_queries(("offer_id:1,2",), (_op("product"),), _catalog())
    assert listed[0].filters[0].op == "in"
    assert listed[0].filters[0].value == (1, 2)
    assert "IN" in build_template(listed[0], catalog)


def test_filter_shape_mismatch_fails_loud() -> None:
    """Tuples ride only in/between; scalars never ride tuples. No silent shapes."""
    from pydantic import ValidationError

    from inquest.runtime.diagnostics import PlannedFilter

    with pytest.raises(ValidationError):
        PlannedFilter(column="id", op="eq", value=(1, 2))
    with pytest.raises(ValidationError):
        PlannedFilter(column="id", op="between", value=5)
    with pytest.raises(ValidationError):
        PlannedFilter(column="id", op="in", value=())


def test_guardrail_accepts_new_rendered_shapes() -> None:
    """BETWEEN, IN, IS NULL, and comparisons are reads; the lock stays shut."""
    catalog = _dated_index()
    window = next(
        plan
        for plan in plan_queries(("2024-05-01",), (_op("events"),), _dated_catalog())
        if plan.kind is PlanReason.WINDOW
    )
    validate_select_only(build_final(window, catalog, "postgresql"))
    listed = plan_queries(("offer_id:1,2",), (_op("product"),), _catalog())[0]
    validate_select_only(
        build_final(listed, {t.table_ref.table_name: t for t in _catalog()}, "oracle")
    )


def test_template_hash_stable_across_date_values() -> None:
    """Same window shape hashes equal across incident dates; values stay out."""
    left = plan_queries(("2024-01-01",), (_op("events"),), _dated_catalog())
    right = plan_queries(("2024-06-01",), (_op("events"),), _dated_catalog())
    catalog = _dated_index()
    assert build_template(left[0], catalog) == build_template(right[0], catalog)
    assert template_hash(build_template(left[0], catalog), left[0].tables, "postgresql") == (
        template_hash(build_template(right[0], catalog), right[0].tables, "postgresql")
    )


def _ask_dated(terms: tuple[str, ...], as_of: datetime | None = None) -> tuple[object, ...]:
    runner = _runner_with(
        _dated_catalog(),
        ({"id": 1, "started_at": "2024-05-01T00:00:00", "level": 3},),
        (_op("events"),),
    )
    return runner, asyncio.run(
        runner.ask(
            _question(query_terms=terms, as_of=as_of),
            corpus=CheckoutCorpus(),
            scope=_scope(),
            sources=[_source()],
            row_limit=10,
        )
    )


def test_dated_pull_marks_rows_with_read_time() -> None:
    """Every planned row carries its read timestamp; the anchor versions it."""
    _, result = _ask_dated(("events", "2024-05-01"))
    assert result.partial is False
    assert result.note == ""
    assert result.rows, "expected at least one planned row"
    assert all(row.evaluated_at is not None for row in result.rows)
    assert all("evaluated_at=" in row.snippet for row in result.rows)


def test_as_of_without_flashback_marks_partial_not_proof() -> None:
    """An incident timestamp with no time travel degrades to partial, loudly."""
    _, result = _ask_dated(("events", "2024-05-01"), as_of=datetime(2024, 1, 1, tzinfo=UTC))
    assert result.partial is True
    assert "flashback" in result.note
    assert result.rows, "partial still returns the live rows it did read"


def test_as_of_rejects_naive_and_future() -> None:
    """Timezone-naive and future incident times fail fast, never silently."""
    runner, _ = _ask_dated(("events",))
    for bad in (datetime(2024, 1, 1), datetime.now(UTC).replace(year=2100)):
        with pytest.raises(PlannedQueryError):
            asyncio.run(
                runner.ask(
                    _question(query_terms=("events",), as_of=bad),
                    corpus=CheckoutCorpus(),
                    scope=_scope(),
                    sources=[_source()],
                    row_limit=10,
                )
            )
