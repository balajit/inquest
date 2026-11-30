"""Port logging wiring. One DEBUG plus one terminal line per call, ids attached."""

from __future__ import annotations

import logging as _stdlib_logging
from collections.abc import Iterator

import pytest

from inquest.foundation.logging import TRACE
from inquest.foundation.logging.core.levels import TracingLogger


class _ListHandler(_stdlib_logging.Handler):
    """Capture records in memory. No formatting, no I/O."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[_stdlib_logging.LogRecord] = []

    def emit(self, record: _stdlib_logging.LogRecord) -> None:
        """Append one record."""
        self.records.append(record)


_LOGGERS = [
    "inquest.code_intel.branches",
    "inquest.code_intel.catalog",
    "inquest.code_intel.db_mapping",
    "inquest.code_intel.java.entity_binding",
    "inquest.code_intel.search",
    "inquest.code_intel.facts",
    "inquest.code_intel.graph",
    "inquest.code_intel.tables",
    "inquest.code_intel.traversal",
    "inquest.profiles.model",
    "inquest.profiles.grants",
    "inquest.profiles.dispatch",
    "inquest.profiles.advisory",
    "inquest.profiles.persistence.repositories",
    "inquest.profiles.persistence.stores",
    "inquest.runtime.logs",
    "inquest.runtime.elastic",
    "inquest.runtime.pool",
    "inquest.runtime.db",
    "inquest.runtime.checkout",
    "inquest.runtime.diagnostics",
    "inquest.runtime.mcp",
    "inquest.runtime.probes",
    "inquest.runtime.signals",
    "inquest.runtime.persistence.repositories",
    "inquest.runtime.persistence.stores",
    "inquest.evidence.gateway",
    "inquest.evidence.selector",
    "inquest.evidence.services",
    "inquest.evidence.fanout",
    "inquest.reasoning.compiler",
    "inquest.reasoning.loop",
    "inquest.intake.lookup",
    "inquest.intake.accept",
    "inquest.intake.vocabulary",
    "inquest.routing.evidence",
    "inquest.routing.services",
    "inquest.routing.signals",
    "inquest.routing.persistence.repositories",
    "inquest.routing.persistence.stores",
    "inquest.registry.persistence.repositories",
    "inquest.registry.persistence.stores",
    "inquest.edge.routes_operator",
    "inquest.operator.org_capture",
    "inquest.operator.bao_credentials",
    "inquest.operator.credentials",
    "inquest.operator.sweep",
    "inquest.operator.poller",
    "inquest.operator.persistence.repositories",
    "inquest.operator.persistence.stores",
    "inquest.operator.reconcile",
    "inquest.runtime.clone_lock",
    "inquest.foundation.resiliency.core.breaker",
    "inquest.foundation.resiliency.core.retry",
    "inquest.foundation.llm.core.factory",
    "inquest.foundation.llm.core.openai",
    "inquest.foundation.llm.core.anthropic",
    "inquest.foundation.llm.core.google",
    "inquest.foundation.llm.core.muse",
    "inquest.foundation.tenancy.core.guards",
    "inquest.foundation.decoration.core.redacted",
]


@pytest.fixture
def _logs() -> Iterator[list[_stdlib_logging.LogRecord]]:
    """Attach a capturing handler to every instrumented logger at TRACE."""
    handler = _ListHandler()
    loggers = [_stdlib_logging.getLogger(name) for name in _LOGGERS]
    for logger in loggers:
        assert isinstance(logger, TracingLogger)
        logger.addHandler(handler)
        logger.setLevel(TRACE)
    yield handler.records
    for logger in loggers:
        logger.removeHandler(handler)
        logger.setLevel(_stdlib_logging.INFO)


def test_signals_store_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Signal marks log DEBUG plus a terminal INFO; reads log DEBUG with found."""
    import asyncio
    from datetime import UTC, datetime

    from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
    from inquest.runtime.persistence.stores import DbSignalsStore

    async def scenario() -> None:
        pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)
        try:
            store = DbSignalsStore(pool)
            await store.amark_verified("t", "shop", True, datetime.now(UTC))
            verified, _ = await store.aget("t", "shop")
            assert verified is True
            assert await store.adelete("t", "shop") is True
        finally:
            await pool.dispose()

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "signals row marked" in line and "tenant_id=t" in line and "datasource_id=shop" in line
        for line in debugs
    )
    assert any(
        "signals row marked" in line and "tenant_id=t" in line and "verified=True" in line
        for line in infos
    )


def test_signals_reader_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Signal reads log DEBUG plus a terminal INFO with the datasource count."""
    import asyncio

    from inquest.routing.signals import DbDatasourceSignalsReader
    from tests.doubles.catalog_ports import PresetSnapshots
    from tests.doubles.routing_ports import ScriptedDatasourceSignals

    async def scenario() -> None:
        fake = ScriptedDatasourceSignals()
        reader = DbDatasourceSignalsReader(signals=fake, snapshots=PresetSnapshots())
        known = await reader.signals_for_tenant("t")
        assert known == {}

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("signals requested" in line and "tenant_id=t" in line for line in debugs)
    assert any(
        "signals answered" in line and "tenant_id=t" in line and "datasources=0" in line
        for line in infos
    )


def test_evidence_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Evidence fetch logs DEBUG plus a terminal INFO with table counts, never content."""
    import asyncio
    from datetime import UTC, datetime

    from inquest.code_intel.model import ColumnSchema, TableRef, TableSchema
    from inquest.routing.evidence import DbTableEvidenceReader
    from inquest.runtime.db import DatabaseDialect, StoredCatalog
    from tests.doubles.catalog_ports import PresetSnapshots, ScriptedTableFailures

    async def scenario() -> None:
        now = datetime.now(UTC)
        snapshot = StoredCatalog(
            tenant_id="t",
            datasource_id="shop",
            dialect=DatabaseDialect.POSTGRESQL,
            fingerprint="fp-1",
            tables=(
                TableSchema(
                    table_ref=TableRef(datasource_id="shop", table_name="orders"),
                    columns=(ColumnSchema(name="id", data_type="TEXT"),),
                ),
            ),
            counts={"orders": 7},
            reflected_at=now,
            checked_at=now,
        )
        reader = DbTableEvidenceReader(PresetSnapshots(snapshot), ScriptedTableFailures())
        joined = await reader.evidence_for("t", "shop")
        assert joined["orders"].row_count == 7
        assert await reader.evidence_for("t", "ghost") == {}

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "evidence requested" in line and "tenant_id=t" in line and "datasource_id=shop" in line
        for line in debugs
    )
    assert any(
        "evidence answered" in line
        and "tenant_id=t" in line
        and "datasource_id=shop" in line
        and "tables=1" in line
        and "scored=1" in line
        for line in infos
    )


def test_erasure_logs_terminal_landmark_with_counts(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Datasource teardown logs one terminal INFO with per-table counts."""
    import asyncio
    from datetime import UTC, datetime

    from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
    from inquest.runtime.db import StoredCatalog
    from inquest.runtime.persistence.stores import DbCatalogStore, DbDatasourceErasure

    async def scenario() -> None:
        pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)
        try:
            now = datetime.now(UTC)
            fields: dict[str, object] = {
                "tenant_id": "t",
                "datasource_id": "shop",
                "dialect": "oracle",
                "fingerprint": "fp",
                "tables": (),
                "counts": {},
                "counts_at": None,
                "outcomes": {},
                "trend_outcomes": {},
                "missing_fk_targets": (),
                "windows": {},
                "reflected_at": now,
                "checked_at": now,
            }
            await DbCatalogStore(pool).aput(StoredCatalog(**fields))  # type: ignore[arg-type]
            removed = await DbDatasourceErasure(pool).aerase("t", "shop")
            assert removed == {"snapshot": 1, "signals": 0, "samples": 0}
        finally:
            await pool.dispose()

    asyncio.run(scenario())
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "datasource erased" in line
        and "tenant_id=t" in line
        and "datasource_id=shop" in line
        and "snapshot=1" in line
        for line in infos
    )


def _messages(records: list[_stdlib_logging.LogRecord], level: int) -> list[str]:
    """Rendered messages at one level."""
    return [record.getMessage() for record in records if record.levelno == level]


def test_search_logs_debug_request_and_info_outcome(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Search emits input detail at DEBUG and the landmark at INFO, once each."""
    from inquest.code_intel.model import RevisionScope
    from inquest.code_intel.search import (
        CodeSearchDocument,
        CodeSearchRequest,
        CodeSearchService,
    )

    request = CodeSearchRequest(
        scope=RevisionScope(repo_ref="shop", revision="a1b2c3d"),
        query="checkout",
        documents=[CodeSearchDocument(path="shop.py", text="def checkout():\n    pass\n")],
    )
    result = CodeSearchService().search(request)
    assert result.hits
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("search request received" in line and "doc_count=1" in line for line in debugs)
    assert sum("search completed" in line for line in infos) == 1
    assert any("hits=1" in line for line in infos)
    assert all("def checkout" not in line for line in debugs + infos)


def test_db_mapping_proposal_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Proposal build logs one DEBUG plus one terminal INFO with identifiers."""
    from inquest.code_intel.db_mapping import DbMappingFinding, DbMappingKind, build_proposal

    proposal = build_proposal(
        "billing-checkout",
        findings=(
            DbMappingFinding(
                kind=DbMappingKind.ENTITY_TABLE,
                table="orders",
                symbol="Order",
                path="model/Order.java",
                line=12,
            ),
        ),
    )
    assert proposal.owned_tables == ("orders",)
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("proposal build requested" in line and "billing-checkout" in line for line in debugs)
    assert sum("proposal built" in line for line in infos) == 1
    assert any("owned=" in line for line in infos)


def test_entity_binding_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Entity binding logs one DEBUG plus one terminal INFO with identifiers."""
    from inquest.code_intel.db_mapping import DbMappingFinding, DbMappingKind
    from inquest.code_intel.java.entity_binding import EntityBindingRequest, bind_entity_tables

    result = bind_entity_tables(
        EntityBindingRequest(
            findings=(
                DbMappingFinding(
                    kind=DbMappingKind.ENTITY_TABLE,
                    table="orders",
                    symbol="Order",
                    path="model/Order.java",
                    line=4,
                ),
            ),
            datasource_id="shop",
        )
    )
    assert [schema.table_ref.table_name for schema in result.tables] == ["orders"]
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "entity binding requested" in line and "datasource_id=shop" in line for line in debugs
    )
    assert sum("entity binding bound" in line for line in infos) == 1
    assert any("tables=1" in line for line in infos)


def test_facts_logs_parse_summary_at_trace(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """The per-file parse loop collapses to one TRACE summary."""
    from inquest.code_intel.facts import CodeFactsDocument, CodeFactsRequest, CodeFactsService
    from inquest.code_intel.model import RevisionScope

    result = CodeFactsService().resolve(
        CodeFactsRequest(
            scope=RevisionScope(repo_ref="shop", revision="a1b2c3d"),
            documents=[CodeFactsDocument(path="shop.py", text="X = 1\n")],
            datasource_id="shop",
        )
    )
    assert result.calls == []
    traces = _messages(_logs, TRACE)
    assert any("corpus parsed" in line and "files=1" in line for line in traces)


def test_branches_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Branch extraction emits input detail at DEBUG and the landmark at INFO."""
    from inquest.code_intel.branches import (
        BranchDocument,
        BranchRequest,
        CodeBranchService,
    )
    from inquest.code_intel.model import RevisionScope

    result = CodeBranchService().resolve(
        BranchRequest(
            scope=RevisionScope(repo_ref="shop", revision="a1b2c3d"),
            documents=[BranchDocument(path="A.java", text="class A {}\n")],
        )
    )
    assert result.facts == []
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("branch request received" in line and "repo_ref=shop" in line for line in debugs)
    assert any(
        "branches resolved" in line and "repo_ref=shop" in line and "facts=0" in line
        for line in infos
    )


def test_profile_transition_warning_carries_edge(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Illegal transitions warn once with the attempted edge."""
    from inquest.profiles import ProfileService, ProfileStatus, TenantProfile

    service = ProfileService()
    service.put(TenantProfile(tenant_id="t", name="checkout", revision="rev-1"))
    assert any("profile stored" in line for line in _messages(_logs, _stdlib_logging.INFO))
    with pytest.raises(Exception, match="illegal profile transition"):
        service.put(
            TenantProfile(
                tenant_id="t",
                name="checkout",
                revision="rev-1",
                status=ProfileStatus.SUSPENDED,
            )
        )
    warnings = _messages(_logs, _stdlib_logging.WARNING)
    assert any(
        "profile transition rejected" in line and "from=draft" in line and "to=suspended" in line
        for line in warnings
    )


def test_grant_refusal_logged_at_info(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Refusals are the always-on business event; successes stay at DEBUG."""
    from inquest.profiles import GrantService

    verdict = GrantService().check("t", "db.read", "shop", "orders")
    assert verdict.allow is False
    assert any(
        "grant check refused" in line and "reason=no_match" in line
        for line in _messages(_logs, _stdlib_logging.INFO)
    )


def test_dispatch_rejected_before_storage(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Unknown profiles refuse with a warning, never an info landmark."""
    from inquest.profiles import DispatchIntent, DispatchTarget, build_profile_services

    _, _, dispatch, _ = build_profile_services()
    intent = DispatchIntent(
        tenant_id="t",
        name="nightly",
        profile="missing",
        action="probe.run",
        target=DispatchTarget(datasource_id="shop", system="catalog"),
        capability="probe.run",
        resource="catalog",
        dispatch_key="k-9",
    )
    with pytest.raises(Exception, match="no profile"):
        dispatch.dispatch(intent)
    warnings = _messages(_logs, _stdlib_logging.WARNING)
    assert any("reason=no_profile" in line and "k-9" in line for line in warnings)
    assert not any("dispatch recorded" in line for line in _messages(_logs, _stdlib_logging.INFO))


def test_log_search_truncation_warns(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Ceilings warn with the cut parameters; the landmark keeps the outcome."""
    import asyncio
    from datetime import UTC, datetime

    from inquest.runtime import InMemoryLogSearchService, LogHit, LogSearchRequest, RuntimeConfig

    service = InMemoryLogSearchService(
        RuntimeConfig(max_limit=1, max_window=1),
        hits=[
            LogHit(
                id="1",
                index="app",
                timestamp=datetime(2026, 1, 1, tzinfo=UTC),
                message="one",
                tenant_id="t",
                fields={},
            ),
            LogHit(
                id="2",
                index="app",
                timestamp=datetime(2026, 1, 2, tzinfo=UTC),
                message="two",
                tenant_id="t",
                fields={},
            ),
        ],
    )
    result = asyncio.run(service.search(LogSearchRequest(tenant_id="t", index="app")))
    assert result.truncated is True
    assert any("log search truncated" in line for line in _messages(_logs, _stdlib_logging.WARNING))
    assert any("truncated=True" in line for line in _messages(_logs, _stdlib_logging.INFO))


def test_breaker_open_warns_with_name(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Open circuits warn once with the breaker name."""
    from inquest.foundation.resiliency import ResiliencyConfig, get_breaker

    breaker = get_breaker("log-probe", ResiliencyConfig(breaker_fail_max=2))

    def _boom() -> None:
        raise ConnectionError("down")

    with pytest.raises(ConnectionError):
        breaker.call(_boom)
    from inquest.foundation.resiliency import ResiliencyError

    with pytest.raises(ResiliencyError):
        breaker.call(_boom)
    assert any(
        "breaker open" in line and "name=log-probe" in line
        for line in _messages(_logs, _stdlib_logging.WARNING)
    )


def test_retry_logs_each_attempt(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Every scheduled retry leaves one warning with attempt and kind."""
    from inquest.foundation.resiliency import ResiliencyConfig, retry_typed

    policy = ResiliencyConfig(max_attempts=2, base_delay_s=0.0, jitter_s=0.0)

    @retry_typed(policy)
    def _flaky() -> str:
        raise ConnectionError("down")

    with pytest.raises(ConnectionError):
        _flaky()
    assert any(
        "retry scheduled" in line and "attempt=1" in line
        for line in _messages(_logs, _stdlib_logging.WARNING)
    )


def test_tenant_rejection_warns(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Guard rejections warn with the reason, never the payload."""
    from inquest.foundation.context import clear_all
    from inquest.foundation.tenancy import tenant_scoped

    clear_all()

    @tenant_scoped
    def _work() -> str:
        return "done"

    with pytest.raises(Exception, match="tenant missing"):
        _work()
    assert any(
        "tenant scope rejected" in line for line in _messages(_logs, _stdlib_logging.WARNING)
    )


def test_catalog_capture_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catalog capture logs one DEBUG plus one terminal INFO with identifiers."""
    import asyncio

    from pydantic import SecretStr

    from inquest.runtime.db import (
        DatabaseCatalogRequest,
        DatabaseCatalogService,
        DatabaseDialect,
        DatasourceRef,
        InMemoryCatalogStore,
        ReflectedTable,
    )
    from tests.doubles import AllowAllGrants

    async def _fake_reflect(
        source: object,
        table_allowlist: object = None,
        count_timeout_s: object = None,
        count_budget_s: object = None,
    ) -> list[ReflectedTable]:
        _ = (source, table_allowlist, count_timeout_s, count_budget_s)
        return []

    service = DatabaseCatalogService(AllowAllGrants(), InMemoryCatalogStore())
    monkeypatch.setattr(service, "_reflect", _fake_reflect)
    request = DatabaseCatalogRequest(
        tenant_id="t",
        source=DatasourceRef(
            datasource_id="shop",
            dialect=DatabaseDialect.POSTGRESQL,
            dsn=SecretStr("postgresql+asyncpg://u:p@db.internal/db"),
        ),
        force_refresh=True,
    )
    result = asyncio.run(service.capture(request))
    assert result.tables == ()
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "catalog capture requested" in line and "datasource_id=shop" in line for line in debugs
    )
    assert any("catalog captured" in line and "tenant_id=t" in line for line in infos)
    assert not any("db.internal" in line for line in debugs + infos)


def test_catalog_index_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Catalog indexing logs one DEBUG plus one terminal INFO with identifiers."""
    from inquest.code_intel import TableRef, TableSchema, build_catalog_index

    result = build_catalog_index(
        (TableSchema(table_ref=TableRef(datasource_id="shop", table_name="orders")),),
        datasource_id="shop",
    )
    assert result.datasource_id == "shop"
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("catalog index requested" in line and "tables=1" in line for line in debugs)
    assert any("catalog indexed" in line and "datasource_id=shop" in line for line in infos)


def test_catalog_grants_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Catalog grant gating logs one DEBUG plus one terminal INFO with identifiers."""
    from inquest.runtime.db import ReflectedTable, admit_tables
    from tests.doubles import AllowAllGrants

    admitted, forms = admit_tables(AllowAllGrants(), "t", "shop", [ReflectedTable(name="orders")])
    assert [table.name for table in admitted] == ["orders"]
    assert forms == {"orders": "orders"}
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "catalog grant check requested" in line and "datasource_id=shop" in line for line in debugs
    )
    assert any("catalog grants admitted" in line and "tenant_id=t" in line for line in infos)


def test_oracle_helpers_log_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Oracle helpers log one DEBUG plus one terminal INFO each."""
    from inquest.runtime.db import (
        ORACLE_TEMPORAL_TYPES,
        ReflectedColumn,
        TablePartition,
        classify_event_time,
        find_missing_fk_targets,
        run_with_budget,
        select_recent_partitions,
    )

    assert (
        classify_event_time(
            (ReflectedColumn(name="CREATED_AT", data_type="TIMESTAMP(6)"),),
            ORACLE_TEMPORAL_TYPES,
        )
        == "CREATED_AT"
    )
    assert [
        p.name for p in select_recent_partitions((TablePartition(name="p", position=1),), 5)
    ] == ["p"]
    assert find_missing_fk_targets([]) == ()
    assert run_with_budget(lambda: 1, 5.0, label="t") == 1
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("event-time classification requested" in line for line in debugs)
    assert any("event-time classified" in line and "candidate=" in line for line in infos)
    assert any("partition slice requested" in line for line in debugs)
    assert any("partition slice selected" in line and "kept=" in line for line in infos)
    assert any("missing-target scan requested" in line for line in debugs)
    assert any("missing foreign-key targets scanned" in line for line in infos)
    assert any("budgeted call requested" in line for line in debugs)
    assert any("budgeted call completed" in line for line in infos)


def test_evidence_retrieve_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Gateway retrieve logs one DEBUG plus one terminal INFO with identifiers."""
    import asyncio

    from inquest.evidence.model import EvidenceRequest, EvidenceRow, EvidenceSource
    from inquest.evidence.services import build_evidence_gateway_services
    from tests.doubles import AllowAllGrants

    (service,) = build_evidence_gateway_services(AllowAllGrants())
    from inquest.evidence.gateway import InMemoryEvidenceGateway

    assert isinstance(service, InMemoryEvidenceGateway)
    service.preload(
        EvidenceRow(
            tenant_id="t",
            source=EvidenceSource.CODE,
            datasource_id="shop",
            ref="shop.py",
            snippet="checkout failed",
            score=1.0,
        )
    )
    result = asyncio.run(service.retrieve(EvidenceRequest(tenant_id="t", query="checkout")))
    assert result.total == 1
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("evidence request received" in line and "tenant_id=t" in line for line in debugs)
    assert any("evidence retrieved" in line and "rows=1" in line for line in infos)
    assert not any("checkout failed" in line for line in debugs + infos)


def test_evidence_fanout_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Fanned-out retrieve logs one DEBUG plus one terminal INFO with identifiers."""
    import asyncio

    from inquest.code_intel.facts import CodeFactsService
    from inquest.code_intel.model import RevisionScope
    from inquest.code_intel.search import CodeSearchDocument, CodeSearchService
    from inquest.code_intel.tables import CodeDdlDocument, CodeTableLinkService
    from inquest.evidence.fanout import FannedOutEvidenceGateway, GatewayProviders
    from inquest.evidence.model import EvidenceRequest, EvidenceSource
    from inquest.runtime.checkout import CheckoutCorpus
    from inquest.runtime.logs import InMemoryLogSearchService
    from tests.doubles import AllowAllGrants, ScriptedCatalog

    providers = GatewayProviders(
        grants=AllowAllGrants(),
        code_search=CodeSearchService(),
        code_facts=CodeFactsService(),
        code_tables=CodeTableLinkService(),
        log_search=InMemoryLogSearchService(),
        catalog=ScriptedCatalog(),
        corpus=CheckoutCorpus(
            documents=(CodeSearchDocument(path="shop.py", text="def checkout():\n    pass\n"),),
            ddl_docs=(
                CodeDdlDocument(
                    path="schema.sql",
                    text="CREATE TABLE orders (id INTEGER PRIMARY KEY);",
                ),
            ),
        ),
        scope=RevisionScope(repo_ref="checkout", revision="rev-1"),
        table_datasource_id="shop",
        log_index="app",
        catalog_sources=(),
    )
    gateway = FannedOutEvidenceGateway(providers)
    result = asyncio.run(
        gateway.retrieve(
            EvidenceRequest(tenant_id="t", query="checkout", sources=(EvidenceSource.CODE,))
        )
    )
    assert result.total == 1
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("evidence fanout requested" in line and "tenant_id=t" in line for line in debugs)
    assert any("evidence fanout retrieved" in line and "rows=1" in line for line in infos)
    assert not any("checkout failed" in line for line in debugs + infos)


def test_probe_run_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Probe run logs one DEBUG plus one terminal INFO with identifiers."""
    from pydantic import SecretStr

    from inquest.foundation.secrets.core.refs import SecretRef
    from inquest.profiles.model import SubjectRef, TenantProfile
    from inquest.profiles.probes import ProbeDefinition
    from inquest.runtime.db import DatasourceRef
    from inquest.runtime.probes import DatabaseProbeRunner
    from tests.doubles import PresetProfiles

    async def _ok(source: DatasourceRef, timeout_s: float) -> None:
        _ = (source, timeout_s)

    monkeypatch.setattr("inquest.runtime.probes.run_select_one", _ok)
    profiles = PresetProfiles(
        TenantProfile(
            tenant_id="t",
            name="checkout",
            subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
            revision="rev-1",
        )
    )

    def _secret(ref: SecretRef) -> SecretStr | None:
        _ = ref
        return SecretStr("postgresql+asyncpg://u:p@localhost/db")

    runner = DatabaseProbeRunner(profiles, _secret, "t", "checkout")
    result = runner.run(ProbeDefinition(datasource_id="shop", system="catalog", name="shop-db"))
    assert result.probe == "shop-db"
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos_and_warnings = _messages(_logs, _stdlib_logging.INFO) + _messages(
        _logs, _stdlib_logging.WARNING
    )
    assert any("probe run requested" in line and "probe=shop-db" in line for line in debugs)
    assert any(
        "probe run completed" in line and "probe=shop-db" in line for line in infos_and_warnings
    )


def test_diagnostic_ask_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Diagnostic ask logs one DEBUG plus one terminal INFO with identifiers."""
    import asyncio

    from pydantic import SecretStr

    from inquest.code_intel.facts import CodeFactsService
    from inquest.code_intel.model import RevisionScope, TableRef, TableSchema
    from inquest.profiles.grants import GrantPort
    from inquest.runtime.checkout import CheckoutCorpus
    from inquest.runtime.config import DiagnosticQueryConfig
    from inquest.runtime.db import DatabaseDialect, DatasourceRef
    from inquest.runtime.diagnostics import DiagnosticQuestion, DiagnosticRunner
    from tests.doubles import AllowAllGrants, ScriptedCatalog, ScriptedQueryBank
    from tests.doubles.mcp_ports import ScriptedMcpQuery

    table = TableSchema(
        table_ref=TableRef(datasource_id="shop", table_name="orders"),
        columns=(),
        primary_key=(),
        foreign_keys=(),
    )
    grants: GrantPort = AllowAllGrants()
    runner = DiagnosticRunner(
        grants,
        ScriptedCatalog(table, tenant_id="t", datasource_id="shop"),
        CodeFactsService(),
        {"shop": ScriptedMcpQuery({"id": 1})},
        {"shop": "crystal-it"},
        ScriptedQueryBank(),
        DiagnosticQueryConfig(base_delay_s=0.0, jitter_s=0.0),
    )
    source = DatasourceRef(
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        dsn=SecretStr("postgresql+asyncpg://u:p@localhost/db"),
    )
    evidence = asyncio.run(
        runner.ask(
            DiagnosticQuestion(tenant_id="t", datasource_id="shop", query_terms=("orders",)),
            CheckoutCorpus(),
            RevisionScope(repo_ref="checkout", revision="rev-1"),
            [source],
        )
    )
    assert len(evidence.rows) == 1
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("diagnostic ask requested" in line and "tenant_id=t" in line for line in debugs)
    assert any("diagnostic ask completed" in line and "rows=1" in line for line in infos)
    assert not any("SELECT" in line for line in debugs + infos)


def test_reasoning_compile_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Compiler logs one DEBUG plus one terminal INFO with identifiers."""
    import asyncio

    from inquest.evidence.model import EvidenceResult, EvidenceRow, EvidenceSource
    from inquest.profiles.model import TenantProfile
    from inquest.reasoning.compiler import ContextCompilerService
    from inquest.reasoning.model import CompileRequest

    request = CompileRequest(
        tenant_id="t",
        investigation_id="i",
        frame_id="f",
        frame_version="v1",
        evidence=EvidenceResult(
            entries=(
                EvidenceRow(
                    tenant_id="t",
                    source=EvidenceSource.TABLE,
                    datasource_id="shop",
                    ref="orders",
                    snippet="id, offer_id",
                ),
            ),
            total=1,
        ),
        profile=TenantProfile(tenant_id="t", name="n", revision="r1"),
    )
    compiled = asyncio.run(ContextCompilerService().compile(request))
    assert len(compiled.sections) == 2
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("reasoning compile requested" in line and "tenant_id=t" in line for line in debugs)
    assert any("reasoning compile completed" in line and "sections=2" in line for line in infos)
    assert not any("offer_id" in line for line in debugs + infos)


def test_reasoning_turn_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Turn run logs one DEBUG plus one terminal INFO with identifiers."""
    import asyncio
    import json

    from inquest.evidence.model import EvidenceRow, EvidenceSource
    from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
    from inquest.profiles.model import SubjectRef, TenantProfile
    from inquest.reasoning.compiler import ContextCompilerService
    from inquest.reasoning.config import ReasoningConfig
    from inquest.reasoning.loop import TurnLoopService
    from inquest.reasoning.model import TurnRequest
    from inquest.reasoning.persistence.stores import DbClaimStore, DbTurnStore
    from tests.doubles import PresetProfiles, ScriptedEvidence, ScriptedMemory, ScriptedProvider

    async def scenario() -> None:
        pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)
        try:
            service = TurnLoopService(
                provider=ScriptedProvider(json.dumps({"action": "abstain"})),
                compiler=ContextCompilerService(),
                memory=ScriptedMemory(),
                evidence=ScriptedEvidence(
                    EvidenceRow(
                        tenant_id="t",
                        source=EvidenceSource.TABLE,
                        datasource_id="shop",
                        ref="orders",
                        snippet="orders id",
                    )
                ),
                profiles=PresetProfiles(
                    TenantProfile(
                        tenant_id="t",
                        name="default",
                        revision="r1",
                        subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
                    )
                ),
                turns=DbTurnStore(pool),
                claims=DbClaimStore(pool),
                config=ReasoningConfig(),
            )
            result = await service.run_turn(
                TurnRequest(
                    tenant_id="t",
                    investigation_id="i",
                    frame_id="f",
                    frame_version="v1",
                    turn_index=0,
                    query="orders",
                )
            )
            assert result.action.value == "abstain"
            return result
        finally:
            await pool.dispose()

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("reasoning turn requested" in line and "tenant_id=t" in line for line in debugs)
    assert any("reasoning turn completed" in line and "action=abstain" in line for line in infos)
    assert not any("orders id" in line for line in debugs + infos)


def test_intake_lookup_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Lookup logs one DEBUG plus one terminal INFO with identifiers."""
    import asyncio

    from inquest.evidence.model import EvidenceRow, EvidenceSource
    from inquest.intake.lookup import RunLookupService
    from inquest.reasoning.model import ClaimCitation, ClaimDraft
    from tests.doubles import ScriptedClaimSource, ScriptedEvidence

    claims = ScriptedClaimSource(
        ClaimDraft(
            tenant_id="t",
            investigation_id="i",
            statement="orders broke",
            citations=(
                ClaimCitation(
                    source=EvidenceSource.TABLE,
                    datasource_id="shop",
                    ref="orders",
                ),
            ),
        )
    )
    evidence = ScriptedEvidence(
        EvidenceRow(
            tenant_id="t",
            source=EvidenceSource.TABLE,
            datasource_id="shop",
            ref="orders",
            snippet="id, offer_id",
        )
    )
    result = asyncio.run(RunLookupService(claims=claims, evidence=evidence).lookup("t", "i"))
    assert result.found is True
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("intake lookup requested" in line and "tenant_id=t" in line for line in debugs)
    assert any("intake lookup completed" in line and "rows=1" in line for line in infos)
    assert not any("orders broke" in line for line in debugs + infos)
    assert not any("offer_id" in line for line in debugs + infos)


def test_intake_accept_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Accept logs one DEBUG plus one terminal INFO with identifiers."""
    import asyncio

    from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
    from inquest.intake.model import IntakeRequest
    from inquest.intake.services import build_intake_accept_service
    from inquest.profiles.model import ProfileStatus, SubjectRef, TenantProfile
    from tests.doubles import AllowAllGrants, PresetProfiles, ScriptedRunDispatch

    async def scenario() -> None:
        pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)
        try:
            profiles = PresetProfiles(
                TenantProfile(
                    tenant_id="t",
                    name="checkout",
                    subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
                    revision="rev-1",
                    status=ProfileStatus.ACTIVE,
                )
            )
            service = build_intake_accept_service(
                pool, profiles, AllowAllGrants(), ScriptedRunDispatch()
            )
            request = IntakeRequest(tenant_id="t", problem="orders:28000 is missing")
            job = await service.accept(request)
            assert job.disposition.value == "accepted"
        finally:
            await pool.dispose()

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("intake accept requested" in line and "tenant_id=t" in line for line in debugs)
    assert any(
        "intake accept completed" in line
        and "disposition=accepted" in line
        and "profile=checkout" in line
        and "revision=rev-1" in line
        and "vocab_tables=0" in line
        and "vocab_terms=0" in line
        for line in infos
    )
    assert not any("orders:28000 is missing" in line for line in debugs + infos)


def test_intake_batch_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Batch logs one DEBUG plus one terminal INFO with identifiers and counts."""
    import asyncio

    from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
    from inquest.intake.model import BatchIntakeRequest, IntakeRequest, IntentTemplate
    from inquest.intake.services import build_intake_accept_service
    from inquest.profiles.model import ProfileStatus, SubjectRef, TenantProfile
    from tests.doubles import AllowAllGrants, PresetProfiles, ScriptedRunDispatch

    async def scenario() -> None:
        pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)
        try:
            profiles = PresetProfiles(
                TenantProfile(
                    tenant_id="t",
                    name="checkout",
                    subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
                    revision="rev-1",
                    status=ProfileStatus.ACTIVE,
                )
            )
            service = build_intake_accept_service(
                pool, profiles, AllowAllGrants(), ScriptedRunDispatch()
            )
            request = BatchIntakeRequest(
                tenant_id="t",
                items=(
                    IntakeRequest(tenant_id="t", problem="alpha broke"),
                    IntakeRequest(
                        tenant_id="t",
                        problem="unknown area broke",
                        intent=IntentTemplate(profile="missing"),
                    ),
                    IntakeRequest(tenant_id="t", problem="alpha broke"),
                ),
            )
            result = await service.accept_batch(request)
            assert [job.disposition.value for job in result.jobs] == [
                "accepted",
                "rejected",
                "duplicate",
            ]
        finally:
            await pool.dispose()

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "intake batch requested" in line and "tenant_id=t" in line and "items=3" in line
        for line in debugs
    )
    assert any(
        "intake batch completed" in line
        and "items=3" in line
        and "accepted=1" in line
        and "rejected=1" in line
        and "duplicates=1" in line
        for line in infos
    )
    assert not any("alpha broke" in line for line in debugs + infos)


def test_llm_completion_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Completion logs one DEBUG plus one terminal INFO with identifiers, never content."""
    import asyncio

    import httpx

    from inquest.foundation.llm.config import LlmConfig
    from inquest.foundation.llm.core.factory import build_llm_client
    from inquest.foundation.llm.core.model import ChatMessage, ChatRole, CompletionRequest

    def _handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "timed out"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 2},
            },
        )

    async def scenario() -> None:
        http = httpx.AsyncClient(transport=httpx.MockTransport(_handle))
        config = LlmConfig(
            llm_default_provider="openai",
            llm_default_model="m",
            llm_openai_messaging_api_key="secret-key",
        )
        client = build_llm_client(config, http)
        result = await client.complete(
            CompletionRequest(
                messages=(ChatMessage(role=ChatRole.USER, content="why did checkout fail?"),)
            )
        )
        assert result.text == "timed out"

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("llm completion requested" in line and "provider=openai" in line for line in debugs)
    assert any(
        "llm completion completed" in line
        and "input_tokens=11" in line
        and "output_tokens=2" in line
        for line in infos
    )
    assert not any("why did checkout fail" in line for line in debugs + infos)
    assert not any("secret-key" in line for line in debugs + infos)


def test_routing_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Routing logs one DEBUG plus one terminal INFO with identifiers, never content."""
    import asyncio

    from inquest.routing.model import RepoEntry, RoutingReference, RoutingRequest
    from inquest.routing.services import build_repo_guiding_agent
    from tests.doubles import ScriptedRepoInventory

    async def scenario() -> None:
        agent = build_repo_guiding_agent(
            ScriptedRepoInventory(
                RepoEntry(
                    repo_root="shop/checkout",
                    service_names=("checkout-handler",),
                    datasource_ids=("checkout",),
                    owns=("orders",),
                )
            )
        )
        result = await agent.route(
            RoutingRequest(
                tenant_id="t",
                frame_id="frm_abc",
                kind="incident",
                references=(RoutingReference(kind="table", value="orders:1"),),
                query="checkout 500 on /orders",
            )
        )
        assert [hint.repo_root for hint in result.hints] == ["shop/checkout"]

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "routing requested" in line and "tenant_id=t" in line and "frame_id=frm_abc" in line
        for line in debugs
    )
    assert any(
        "routing completed" in line and "hints=1" in line and "top=shop/checkout" in line
        for line in infos
    )
    assert not any("checkout 500 on /orders" in line for line in debugs + infos)


def test_intake_vocabulary_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Vocabulary assembly logs one DEBUG plus one terminal INFO with identifiers."""
    from datetime import UTC, datetime

    from inquest.code_intel.model import ColumnSchema, TableRef, TableSchema
    from inquest.intake.vocabulary import VocabularyService
    from inquest.profiles.model import ProfileStatus, SubjectRef, TenantProfile
    from inquest.runtime.db import DatabaseDialect, StoredCatalog
    from tests.doubles import PresetSnapshots

    now = datetime.now(UTC)
    service = VocabularyService(
        PresetSnapshots(
            StoredCatalog(
                tenant_id="t",
                datasource_id="shop",
                dialect=DatabaseDialect.POSTGRESQL,
                fingerprint="fp-1",
                tables=(
                    TableSchema(
                        table_ref=TableRef(datasource_id="shop", table_name="orders"),
                        columns=(ColumnSchema(name="offer_id", data_type="TEXT"),),
                    ),
                ),
                reflected_at=now,
                checked_at=now,
            )
        )
    )
    profile = TenantProfile(
        tenant_id="t",
        name="checkout",
        subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
        revision="rev-2",
        status=ProfileStatus.ACTIVE,
    )
    view = service.snapshot("t", profile)
    assert len(view.tables) == 1
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("vocabulary snapshot requested" in line and "tenant_id=t" in line for line in debugs)
    assert any(
        "vocabulary snapshot assembled" in line
        and "profile=checkout" in line
        and "revision=rev-2" in line
        and "tables=1" in line
        and "fp-1" in line
        for line in infos
    )


def test_routing_decision_logs_record_replay_and_unwritten(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Decision writes log one DEBUG; replay logs its hit; a failed write warns."""
    import asyncio
    import json

    from inquest.evidence.model import EvidenceRow, EvidenceSource
    from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
    from inquest.foundation.resiliency import FailureKind, ResiliencyError
    from inquest.profiles.model import SubjectRef, TenantProfile
    from inquest.reasoning.compiler import ContextCompilerService
    from inquest.reasoning.config import ReasoningConfig
    from inquest.reasoning.loop import TurnLoopService
    from inquest.reasoning.model import TurnRequest
    from inquest.reasoning.persistence.stores import DbClaimStore, DbTurnStore
    from inquest.routing.model import RepoEntry, RepoHint, RoutingDecision
    from inquest.routing.persistence.stores import DbRoutingDecisionStore
    from tests.doubles import (
        PresetProfiles,
        ScriptedEvidence,
        ScriptedMemory,
        ScriptedProvider,
        ScriptedRepoGuidingAgent,
    )

    class _FailingDecisions(DbRoutingDecisionStore):
        async def record(self, decision: RoutingDecision) -> RoutingDecision:
            raise ResiliencyError("store down", kind=FailureKind.UNAVAILABLE)

    def _decision() -> RoutingDecision:
        return RoutingDecision(
            tenant_id="t",
            investigation_id="i",
            turn_index=0,
            frame_id="f",
            strategy="llm",
            model="judge",
            inventory_digest="digest-1",
            hints=(RepoHint(repo_root="acme-shop", rank=1, reason="judge reads trace"),),
        )

    async def scenario() -> None:
        pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)
        try:
            store = DbRoutingDecisionStore(pool)
            await store.record(_decision())
            await store.record(_decision())
            service = TurnLoopService(
                provider=ScriptedProvider(json.dumps({"action": "abstain"})),
                compiler=ContextCompilerService(),
                memory=ScriptedMemory(),
                evidence=ScriptedEvidence(
                    EvidenceRow(
                        tenant_id="t",
                        source=EvidenceSource.TABLE,
                        datasource_id="shop",
                        ref="orders",
                        snippet="orders id",
                    )
                ),
                profiles=PresetProfiles(
                    TenantProfile(
                        tenant_id="t",
                        name="default",
                        revision="r1",
                        subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
                    )
                ),
                turns=DbTurnStore(pool),
                claims=DbClaimStore(pool),
                config=ReasoningConfig(),
                router=ScriptedRepoGuidingAgent(
                    RepoHint(repo_root="acme-shop", rank=1, reason="judge reads trace"),
                    strategy="llm",
                    inventory=(
                        RepoEntry(
                            repo_root="acme-shop",
                            service_names=("checkout-handler",),
                            datasource_ids=("shop",),
                        ),
                    ),
                ),
                routing_decisions=_FailingDecisions(pool),
            )
            result = await service.run_turn(
                TurnRequest(
                    tenant_id="t",
                    investigation_id="i",
                    frame_id="f",
                    frame_version="v1",
                    turn_index=0,
                    query="orders",
                )
            )
            assert result.action.value == "abstain"
        finally:
            await pool.dispose()

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    warnings = _messages(_logs, _stdlib_logging.WARNING)
    assert any(
        "routing decision recorded" in line and "tenant_id=t" in line and "strategy=llm" in line
        for line in debugs
    )
    assert any("routing decision replayed" in line and "turn_index=0" in line for line in debugs)
    assert any(
        "routing requested" in line and "frame_id=f" in line and "orders" not in line
        for line in debugs
    )
    assert any(
        "routing answered" in line and "strategy=llm" in line and "datasources=shop" in line
        for line in debugs
    )
    assert any(
        "routing decision unwritten" in line
        and "tenant_id=t" in line
        and "investigation_id=i" in line
        for line in warnings
    )


def test_registry_logs_debug_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Registry store logs one DEBUG plus one terminal INFO with identifiers."""
    import asyncio

    from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
    from inquest.registry.assembly import onboard_repository
    from inquest.registry.persistence.stores import DbRepositoryRegistryStore

    async def scenario() -> None:
        pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)
        try:
            store = DbRepositoryRegistryStore(pool)
            await store.record(
                onboard_repository(
                    "t",
                    "shop/checkout",
                    "checkout",
                    ("checkout-handler",),
                    ("checkout",),
                    "Takes payment for orders.",
                    (),
                )
            )
        finally:
            await pool.dispose()

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "repository registry recorded" in line
        and "tenant_id=t" in line
        and "repo_root=shop/checkout" in line
        for line in debugs
    )
    assert any(
        "repository registry stored" in line and "tenant_id=t" in line and "digest=" in line
        for line in infos
    )


def test_registry_corrupt_row_warns_with_identity(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """A corrupt row warns once naming tenant and repo, then raises typed."""
    from types import SimpleNamespace

    import pytest

    from inquest.registry.persistence.repositories import RegistryRowError, _row_to_domain

    legacy = SimpleNamespace(
        tenant_id="t",
        repo_root="shop/legacy",
        name="legacy",
        services=["legacy-service"],
        external_services=[{"bogus": "not-a-connection"}],
        datasources=[],
        owns=[],
        aliases=[],
        exposed_paths=[],
        summary="",
        responsibilities="",
        workflows="",
        inventory_digest="",
        registry_digest="",
        source_revision="",
        evidence={},
    )
    with pytest.raises(RegistryRowError, match="shop/legacy"):
        _row_to_domain(legacy)  # type: ignore[arg-type]
    warnings = _messages(_logs, _stdlib_logging.WARNING)
    assert any(
        "registry row violates the capture contract" in line
        and "tenant_id=t" in line
        and "repo_root=shop/legacy" in line
        for line in warnings
    )


def test_org_capture_refused_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """A dead token logs the run request at DEBUG and the refusal once."""
    import asyncio

    from pydantic import SecretStr

    from inquest.operator.github import GitHubError
    from inquest.operator.org_capture import run_org_capture, start_run_record

    class _DeadGithub:
        async def verify_token(self, token: object) -> object:
            raise GitHubError("github rejected the token")

        async def list_repos(self, token: object, org: str) -> object:
            raise AssertionError("enumeration must not run after refusal")

    run = start_run_record("t", "shop", "acme", "github")
    finished = asyncio.run(
        run_org_capture(
            run=run,
            org="acme",
            token=SecretStr("dead"),
            github=_DeadGithub(),  # type: ignore[arg-type]
            clone=None,  # type: ignore[arg-type]
            registry=None,  # type: ignore[arg-type]
        )
    )
    assert finished.state == "refused"
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    warnings = _messages(_logs, _stdlib_logging.WARNING)
    assert any("org capture run started" in line and "tenant_id=t" in line for line in debugs)
    assert any("org capture refused" in line and "tenant_id=t" in line for line in warnings)


def test_clone_lock_logs_hold_and_busy(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """One hold logs at INFO; the refused second writer warns once."""
    import tempfile
    from pathlib import Path

    from inquest.runtime.clone_lock import CloneBusy, hold_clone_lock

    dest = Path(tempfile.mkdtemp()) / "shop"
    try:
        with hold_clone_lock(dest):
            try:
                with hold_clone_lock(dest):
                    raise AssertionError("second hold must not succeed")
            except CloneBusy:
                pass
    finally:
        marker = dest.parent / "shop.lock"
        if marker.exists():
            marker.unlink()
    infos = _messages(_logs, _stdlib_logging.INFO)
    warnings = _messages(_logs, _stdlib_logging.WARNING)
    assert any("clone lock held" in line for line in infos)
    assert any("clone lock busy" in line for line in warnings)


def test_key_tables_ranking_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
    tmp_path,
) -> None:
    """Key-table ranking logs one DEBUG plus one terminal INFO with identifiers."""
    import subprocess
    from pathlib import Path

    from inquest.edge.routes_operator import _key_tables
    from inquest.registry.assembly import onboard_repository

    fixture = Path("tests/fixtures/c05/sample-java-db").resolve()
    dest = tmp_path / "t" / "acme" / "shop"
    dest.parent.mkdir(parents=True)
    import shutil

    shutil.copytree(fixture, dest)
    subprocess.run(["git", "init"], cwd=dest, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=dest, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "seed"],
        cwd=dest,
        check=True,
        capture_output=True,
    )
    entry = onboard_repository(
        "t", "acme/shop", "shop", ("shop-service",), ("postgresql",), "Shop.", ()
    )
    report = _key_tables("acme/shop", dest, entry, "default", 20)
    assert report.repo_root == "acme/shop"
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("key tables requested" in line and "repo_root=acme/shop" in line for line in debugs)
    assert any("key tables ranked" in line and "repo_root=acme/shop" in line for line in infos)


def test_bao_credential_store_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Bao-routed puts log one DEBUG plus one INFO with ids, never the secret."""
    import asyncio

    from inquest.operator.bao_credentials import BaoCredentialStore

    class _Inner:
        def __init__(self) -> None:
            self.rows: dict[tuple[str, str], tuple[str, bytes]] = {}

        async def put(
            self,
            tenant_id: str,
            name: str,
            provider: str,
            plaintext: bytes,
            scopes: tuple[str, ...],
        ) -> None:
            self.rows[(tenant_id, name)] = (provider, plaintext)

        async def fetch_plaintext(self, tenant_id: str, name: str) -> bytes | None:
            stored = self.rows.get((tenant_id, name))
            return stored[1] if stored is not None else None

        async def provider_of(self, tenant_id: str, name: str) -> str | None:
            stored = self.rows.get((tenant_id, name))
            return stored[0] if stored is not None else None

        def supports_provider(self, provider: str) -> bool:
            return True

        async def revoke(self, tenant_id: str, name: str) -> bool:
            return self.rows.pop((tenant_id, name), None) is not None

        async def list_summaries(self, tenant_id: str) -> list:
            return []

    class _Bao:
        def __init__(self) -> None:
            self.secrets: dict[str, dict[str, str]] = {}

        async def put_secret(self, path: str, data: dict[str, str]) -> None:
            self.secrets[path] = dict(data)

        async def get_secret(self, path: str) -> dict[str, str] | None:
            return self.secrets.get(path)

        async def delete_secret(self, path: str) -> None:
            self.secrets.pop(path, None)

    store = BaoCredentialStore(_Inner(), _Bao())  # type: ignore[arg-type]
    dsn = "postgresql+asyncpg://billing_ro:s3cret@db.internal:5432/billing"
    asyncio.run(store.put("t", "billing", "db", dsn.encode(), ()))
    assert asyncio.run(store.fetch_plaintext("t", "billing")) == dsn.encode()
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "bao credential store requested" in line and "tenant_id=t" in line for line in debugs
    )
    assert any("bao credential stored" in line and "name=billing" in line for line in infos)
    assert any(
        "bao credential fetch requested" in line and "tenant_id=t" in line for line in debugs
    )
    assert any("bao credential fetched" in line and "name=billing" in line for line in infos)
    assert all("s3cret" not in line for line in debugs + infos)


def test_database_intake_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Database intake logs one DEBUG plus one INFO with ids, never the DSN."""
    import asyncio

    from pydantic import SecretStr

    from inquest.operator.credentials import receive_database_credential
    from tests.doubles.operator_ports import FakeCredentials

    async def _pass(dsn: SecretStr, dialect: str) -> None:
        pass

    stores = FakeCredentials()
    dsn = "postgresql+asyncpg://billing_ro:s3cret@db.internal:5432/billing"
    scopes = asyncio.run(
        receive_database_credential("t", "billing", SecretStr(dsn), "postgresql", stores, _pass)
    )
    assert scopes == ()
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "database credential intake requested" in line and "tenant_id=t" in line for line in debugs
    )
    assert sum("database credential accepted" in line for line in infos) == 1
    assert any("name=billing" in line for line in infos)
    assert all("s3cret" not in line for line in debugs + infos)


def test_datasource_sweep_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Sweep worker logs one DEBUG plus one terminal INFO with identifiers."""
    import asyncio

    from pydantic import SecretStr

    from inquest.operator.sweep import run_datasource_sweep, start_sweep_record
    from inquest.runtime.db import (
        DatabaseCatalogRequest,
        DatabaseDialect,
        DatasourceRef,
    )
    from tests.doubles import ScriptedCatalog

    run, fresh = start_sweep_record("t", "shop")
    assert fresh is True
    request = DatabaseCatalogRequest(
        tenant_id="t",
        source=DatasourceRef(
            datasource_id="shop",
            dialect=DatabaseDialect.POSTGRESQL,
            dsn=SecretStr("postgresql+asyncpg://u:p@db.internal/db"),
        ),
        force_refresh=True,
    )
    asyncio.run(run_datasource_sweep(run=run, catalog=ScriptedCatalog(), request=request))
    assert run.state == "done"
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "datasource sweep started" in line
        and "tenant_id=t" in line
        and "datasource_id=shop" in line
        for line in debugs
    )
    assert sum("datasource sweep completed" in line for line in infos) == 1
    assert any("run_id=" + run.run_id in line for line in infos)
    assert not any("localhost" in line for line in debugs + infos)


def test_datasource_sweep_failure_logs_terminal_error(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Sweep failure logs a terminal ERROR with traceback and keeps the reason."""
    import asyncio

    from pydantic import SecretStr

    from inquest.operator.sweep import run_datasource_sweep, start_sweep_record
    from inquest.runtime.db import (
        DatabaseCatalogRequest,
        DatabaseDialect,
        DatasourceRef,
    )

    class _Broken:
        async def capture(self, request: DatabaseCatalogRequest) -> object:
            raise RuntimeError("reflection refused: gone")

    run, _ = start_sweep_record("t", "brittle")
    request = DatabaseCatalogRequest(
        tenant_id="t",
        source=DatasourceRef(
            datasource_id="brittle",
            dialect=DatabaseDialect.POSTGRESQL,
            dsn=SecretStr("postgresql+asyncpg://u:p@db.internal/db"),
        ),
        force_refresh=True,
    )
    asyncio.run(run_datasource_sweep(run=run, catalog=_Broken(), request=request))  # type: ignore[arg-type]
    assert run.state == "failed"
    assert run.detail == "catalog capture failed"
    errors = _messages(_logs, _stdlib_logging.ERROR)
    assert any(
        "datasource sweep failed" in line
        and "tenant_id=t" in line
        and "datasource_id=brittle" in line
        for line in errors
    )


def test_failure_store_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Ledger record plus counts log DEBUG each and one INFO landmark."""
    import asyncio

    from inquest.foundation.persistence import DatabaseName, EnginePool
    from inquest.foundation.persistence.core.base import InvestigationsBase
    from inquest.runtime.db import FailureStage, TableFailure, TableOutcome
    from inquest.runtime.persistence.stores import DbTableFailureStore

    pool = EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )

    async def scenario() -> dict[str, int]:
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)
        store = DbTableFailureStore(pool)
        await store.record_batch(
            (
                TableFailure(
                    tenant_id="t",
                    datasource_id="shop",
                    qualified_key="orders",
                    stage=FailureStage.STRUCTURE,
                    outcome=TableOutcome.GUARDED,
                ),
            )
        )
        return await store.counts_for("t", "shop")

    try:
        counts = asyncio.run(scenario())
    finally:
        asyncio.run(pool.dispose())
    assert counts == {"structure:guarded": 1}
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("failure rows recorded" in line for line in debugs)
    assert sum("failure ledger recorded" in line for line in infos) == 1


def test_capture_failures_unwritten_logs_warning(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """A ledger write failure never fails the capture; it logs once with traceback."""
    import asyncio

    from pydantic import SecretStr

    from inquest.runtime.db import (
        DatabaseCatalogRequest,
        DatabaseCatalogService,
        DatabaseDialect,
        DatasourceRef,
        FailureStage,
        InMemoryCatalogStore,
        ReflectedTable,
        TableOutcome,
    )
    from tests.doubles import AllowAllGrants, ScriptedTableFailures

    class _ExplodingFailures(ScriptedTableFailures):
        from inquest.runtime.db import TableFailure as _TableFailure

        async def record_batch(self, failures: tuple[_TableFailure, ...]) -> int:
            raise RuntimeError("ledger down")

    async def _reflect(
        source: object,
        table_allowlist: object = None,
        count_timeout_s: object = None,
        count_budget_s: object = None,
    ) -> list[ReflectedTable]:
        _ = (source, table_allowlist, count_timeout_s, count_budget_s)
        return [
            ReflectedTable(
                name="orders",
                outcome=TableOutcome.GUARDED,
                failure_stage=FailureStage.STRUCTURE,
            )
        ]

    service = DatabaseCatalogService(
        AllowAllGrants(), InMemoryCatalogStore(), failures=_ExplodingFailures()
    )
    service._reflect = _reflect  # type: ignore[method-assign]
    request = DatabaseCatalogRequest(
        tenant_id="t",
        source=DatasourceRef(
            datasource_id="shop",
            dialect=DatabaseDialect.POSTGRESQL,
            dsn=SecretStr("postgresql+asyncpg://u:p@db.internal/db"),
        ),
        force_refresh=True,
    )
    result = asyncio.run(service.capture(request))
    assert [t.table_ref.table_name for t in result.tables] == ["orders"]
    warnings = _messages(_logs, _stdlib_logging.WARNING)
    assert any(
        "catalog failures unwritten" in line
        and "tenant_id=t" in line
        and "datasource_id=shop" in line
        for line in warnings
    )


def test_stats_repository_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Stats put plus janitor log one DEBUG each and one INFO landmark per call."""
    import asyncio
    from datetime import UTC, datetime

    from sqlalchemy import func, select

    from inquest.foundation.persistence import DatabaseName, EnginePool
    from inquest.foundation.persistence.core.base import InvestigationsBase
    from inquest.runtime.db import TableSample
    from inquest.runtime.persistence.models import DatasourceTableStatRow
    from inquest.runtime.persistence.repositories import TableStatsRepository

    pool = EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )

    async def scenario() -> tuple[int, int]:
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)
        async with pool.session(DatabaseName.INVESTIGATIONS) as session:
            repo = TableStatsRepository(session)
            await repo.put_samples(
                [
                    TableSample(
                        tenant_id="t",
                        datasource_id="shop",
                        schema_name="billing",
                        table_name="orders",
                        taken_at=datetime.now(UTC),
                        row_count=7,
                        source="count",
                        duration_ms=None,
                    )
                ]
            )
            await session.commit()
        async with pool.session(DatabaseName.INVESTIGATIONS) as session:
            rows = (
                await session.execute(
                    select(func.count())
                    .select_from(DatasourceTableStatRow)
                    .where(DatasourceTableStatRow.tenant_id == "t")
                )
            ).scalar()
            removed = await TableStatsRepository(session).delete_older_than("t", datetime.now(UTC))
            await session.commit()
            return int(rows or 0), removed

    staged, removed = asyncio.run(scenario())
    asyncio.run(pool.dispose())
    assert staged == 1
    assert removed == 1
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "stats samples staged" in line and "tenant_id=t" in line and "datasource_id=shop" in line
        for line in debugs
    )
    assert sum("stats janitor deleted" in line and "tenant_id=t" in line for line in infos) == 1


def test_poller_tick_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """A poll tick logs one DEBUG at entry and one INFO landmark with the count."""
    import asyncio
    from datetime import datetime

    from inquest.operator.model import Tenant
    from inquest.operator.poller import PollerDeps, run_poll_tick
    from inquest.runtime.db import StoredCatalog, TableSample
    from tests.doubles.operator_ports import FakeDatasourceCatalog, FakeTenants
    from tests.doubles.routing_ports import ScriptedDatasourceSignals

    class _Credentials:
        async def fetch_plaintext(self, tenant_id: str, name: str) -> bytes | None:
            _ = (tenant_id, name)
            return None

    class _Snapshots:
        async def aget(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
            _ = (tenant_id, datasource_id)
            return None

        async def aput_with_samples(
            self, snapshot: StoredCatalog, samples: list[TableSample]
        ) -> StoredCatalog:
            raise AssertionError("no enrolled target should write")

    class _Stats:
        async def delete_older_than(self, tenant_id: str, cutoff: datetime) -> int:
            _ = (tenant_id, cutoff)
            return 0

    tenants = FakeTenants()
    tenants.rows["t"] = Tenant(tenant_id="t", operator_id="op")
    datasources = FakeDatasourceCatalog()

    deps = PollerDeps(
        tenants=tenants,
        datasources=datasources,
        credentials=_Credentials(),
        snapshots=_Snapshots(),
        stats=_Stats(),
        signals=ScriptedDatasourceSignals(),
        verifier=datasources,
    )
    report = asyncio.run(run_poll_tick(deps, datetime.now()))
    assert report.targets == ()
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("poll tick starting" in line for line in debugs)
    assert sum("poll tick finished" in line and "targets=0" in line for line in infos) == 1


def test_catalog_counts_refresh_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inline count refresh logs one DEBUG plus one terminal INFO with identifiers."""
    import asyncio
    from datetime import UTC, datetime, timedelta

    from pydantic import SecretStr

    from inquest.runtime.config import RuntimeConfig
    from inquest.runtime.db import (
        DatabaseCatalogRequest,
        DatabaseCatalogService,
        DatabaseDialect,
        DatasourceRef,
        InMemoryCatalogStore,
        ReflectedColumn,
        ReflectedTable,
        StoredCatalog,
        fingerprint_tables,
        reflect_to_tables,
    )
    from tests.doubles import AllowAllGrants

    now = datetime.now(UTC)
    table = ReflectedTable(
        name="orders",
        schema_name="billing",
        columns=(ReflectedColumn(name="id", data_type="INTEGER", nullable=False),),
        primary_key=("id",),
        foreign_keys=(),
    )
    store = InMemoryCatalogStore(
        [
            StoredCatalog(
                tenant_id="t",
                datasource_id="shop",
                dialect=DatabaseDialect.ORACLE,
                fingerprint=fingerprint_tables([table]),
                tables=reflect_to_tables([table], "shop"),
                counts={"billing.orders": 5},
                counts_at=now - timedelta(hours=25),
                outcomes={},
                missing_fk_targets=(),
                windows={},
                reflected_at=now,
                checked_at=now,
            )
        ]
    )
    service = DatabaseCatalogService(AllowAllGrants(), store, RuntimeConfig())

    async def _reflect(
        source: DatasourceRef,
        table_allowlist: tuple[str, ...] | None = None,
        count_timeout_s: float | None = None,
        count_budget_s: float | None = None,
    ) -> list[ReflectedTable]:
        _ = (source, table_allowlist, count_timeout_s, count_budget_s)
        return [table.model_copy(update={"row_count": 9})]

    monkeypatch.setattr(service, "_reflect", _reflect)
    result = asyncio.run(
        service.capture(
            DatabaseCatalogRequest(
                tenant_id="t",
                source=DatasourceRef(
                    datasource_id="shop",
                    dialect=DatabaseDialect.ORACLE,
                    dsn=SecretStr("oracle+oracledb://u:p@db.internal/svc"),
                ),
            )
        )
    )
    assert result.counts == {"billing.orders": 9}
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "catalog counts refreshing" in line
        and "tenant_id=t" in line
        and "datasource_id=shop" in line
        for line in debugs
    )
    assert sum("catalog counts refreshed" in line for line in infos) == 1


def test_catalog_read_snapshot_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Snapshot reads log one DEBUG with the found flag; misses stay silent data."""
    import asyncio

    from inquest.runtime.db import DatabaseCatalogService, InMemoryCatalogStore
    from tests.doubles import AllowAllGrants

    service = DatabaseCatalogService(AllowAllGrants(), InMemoryCatalogStore())
    found = asyncio.run(service.read_snapshot("t", "shop"))
    assert found is None
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    assert any(
        "catalog snapshot read" in line
        and "tenant_id=t" in line
        and "datasource_id=shop" in line
        and "found=False" in line
        for line in debugs
    )


def test_sweep_run_store_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Sweep run writes log DEBUG with ids; reconcile warns with counts."""
    import asyncio

    from inquest.foundation.persistence import DatabaseName, EnginePool, MetadataBase
    from inquest.operator.persistence.stores import DbSweepRunStore
    from inquest.operator.run_records import SweepRunRecord

    async def scenario() -> None:
        pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        async with pool.engine(DatabaseName.METADATA).begin() as conn:
            await conn.run_sync(MetadataBase.metadata.create_all)
        try:
            store = DbSweepRunStore(pool)
            await store.put(SweepRunRecord(tenant_id="t", datasource_id="shop", run_id="run-1"))
            assert await store.mark_interrupted("t") == 1
        finally:
            await pool.dispose()

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    warnings = _messages(_logs, _stdlib_logging.WARNING)
    assert any(
        "sweep run stored" in line and "tenant_id=t" in line and "run_id=run-1" in line
        for line in debugs
    )
    assert any("sweep runs interrupted" in line and "tenant_id=t" in line for line in warnings)


def test_clone_run_store_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Clone run writes log DEBUG with ids; reconcile warns with counts."""
    import asyncio

    from inquest.foundation.persistence import DatabaseName, EnginePool, MetadataBase
    from inquest.operator.persistence.stores import DbCloneRunStore
    from inquest.operator.run_records import CloneRunRecord

    async def scenario() -> None:
        pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        async with pool.engine(DatabaseName.METADATA).begin() as conn:
            await conn.run_sync(MetadataBase.metadata.create_all)
        try:
            store = DbCloneRunStore(pool)
            await store.put(
                CloneRunRecord(
                    tenant_id="t", repo_root="acme/shop", run_id="clone-1", state="cloning"
                )
            )
            assert await store.requeue_cloning("t") == 1
        finally:
            await pool.dispose()

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    warnings = _messages(_logs, _stdlib_logging.WARNING)
    assert any(
        "clone run stored" in line and "tenant_id=t" in line and "run_id=clone-1" in line
        for line in debugs
    )
    assert any("clone runs requeued" in line and "tenant_id=t" in line for line in warnings)


def test_config_snapshot_store_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """Config capture logs one DEBUG plus one terminal INFO with ids, never values."""
    import asyncio

    from inquest.code_intel.resources import CodeConfigDocument
    from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
    from inquest.runtime.persistence.stores import DbConfigSnapshotStore

    async def scenario() -> None:
        pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)
        try:
            store = DbConfigSnapshotStore(pool)
            docs = (
                CodeConfigDocument(
                    path="application.yaml",
                    text="server:\n  port: 8080\ndb:\n  password: s3cret\n",
                ),
            )
            stored = await store.acapture("t", "shop", docs)
            assert stored.entry_count == 2
            assert await store.aget("t", "shop") == stored
        finally:
            await pool.dispose()

    asyncio.run(scenario())
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any(
        "config row stored" in line and "tenant_id=t" in line and "scope=shop" in line
        for line in debugs
    )
    assert any(
        "config snapshot captured" in line and "tenant_id=t" in line and "scope=shop" in line
        for line in infos
    )
    assert not any("s3cret" in record.getMessage() for record in _logs)


def test_config_collect_logs_request_and_landmark(
    _logs: list[_stdlib_logging.LogRecord],
) -> None:
    """CONFIG collection logs DEBUG plus terminal INFO with counts, never values."""
    import asyncio

    from inquest.code_intel.facts import CodeFactsService
    from inquest.code_intel.model import RevisionScope
    from inquest.code_intel.resources import CodeConfigDocument
    from inquest.code_intel.search import CodeSearchService
    from inquest.code_intel.tables import CodeTableLinkService
    from inquest.evidence.fanout import FannedOutEvidenceGateway, GatewayProviders
    from inquest.evidence.model import EvidenceRequest, EvidenceSource
    from inquest.runtime.checkout import CheckoutCorpus
    from inquest.runtime.logs import InMemoryLogSearchService
    from tests.doubles import AllowAllGrants, ScriptedCatalog, ScriptedConfigSnapshots

    providers = GatewayProviders(
        grants=AllowAllGrants(),
        code_search=CodeSearchService(),
        code_facts=CodeFactsService(),
        code_tables=CodeTableLinkService(),
        log_search=InMemoryLogSearchService(),
        catalog=ScriptedCatalog(),
        corpus=CheckoutCorpus(
            configs=(
                CodeConfigDocument(
                    path="application.yaml",
                    text="server:\n  port: 8080\ndb:\n  password: s3cret\n",
                ),
            )
        ),
        scope=RevisionScope(repo_ref="checkout", revision="rev-1"),
        config=ScriptedConfigSnapshots(),
    )
    gateway = FannedOutEvidenceGateway(providers)
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.CONFIG,)))
    )
    assert result.total == 2
    debugs = _messages(_logs, _stdlib_logging.DEBUG)
    infos = _messages(_logs, _stdlib_logging.INFO)
    assert any("evidence fanout requested" in line and "tenant_id=t" in line for line in debugs)
    assert any("evidence fanout retrieved" in line and "rows=2" in line for line in infos)
    assert not any("s3cret" in record.getMessage() for record in _logs)
