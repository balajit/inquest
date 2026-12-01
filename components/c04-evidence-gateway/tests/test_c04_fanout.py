"""C04 fan-out gateway: live adapters behind the port, failures as misses."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr

from inquest.code_intel.facts import CodeFactsService
from inquest.code_intel.model import (
    RevisionScope,
    TableRef,
    TableSchema,
)
from inquest.code_intel.resources import CodeConfigDocument
from inquest.code_intel.search import CodeSearchDocument, CodeSearchService
from inquest.code_intel.tables import CodeDdlDocument, CodeTableLinkService
from inquest.evidence import (
    EvidenceGatewayPort,
    EvidenceRequest,
    EvidenceSource,
    MissReasonCode,
)
from inquest.evidence.config import EvidenceGatewayConfig
from inquest.evidence.fanout import (
    FannedOutEvidenceGateway,
    GatewayProviders,
    build_fanned_out_gateway,
)
from inquest.foundation.decoration.interface import BudgetEntry
from inquest.foundation.resiliency import FailureKind, ResiliencyError
from inquest.runtime.checkout import CheckoutCorpus
from inquest.runtime.config import DiagnosticQueryConfig
from inquest.runtime.db import (
    DatabaseDialect,
    DatasourceRef,
)
from inquest.runtime.logs import (
    InMemoryLogSearchService,
    LogHit,
    LogSearchRequest,
    LogSearchResult,
)
from tests.doubles import (
    AllowAllGrants,
    DenyAllGrants,
    FailingMcpQuery,
    ScriptedCatalog,
    ScriptedConfigSnapshots,
    ScriptedMcpQuery,
    ScriptedQueryBank,
)
from tests.doubles.fake_ledger import InMemoryLedger


def _scope() -> RevisionScope:
    return RevisionScope(repo_ref="checkout", revision="rev-1")


def _corpus() -> CheckoutCorpus:
    return CheckoutCorpus(
        documents=(CodeSearchDocument(path="shop.py", text="def checkout_orders():\n    pass\n"),),
        facts_docs=(),
        ddl_docs=(
            CodeDdlDocument(
                path="schema.sql",
                text="CREATE TABLE orders (id INTEGER PRIMARY KEY);",
            ),
        ),
        skipped=(),
    )


def _catalog_source() -> DatasourceRef:
    return DatasourceRef(
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        dsn=SecretStr("postgresql+asyncpg://u:p@localhost/db"),
    )


def _providers(
    grants=None,
    log_search=None,
    catalog=None,
    config_table_ds: str = "shop",
    log_index: str = "app",
    config=None,
    configs: tuple = (),
) -> GatewayProviders:
    logs = log_search or InMemoryLogSearchService(
        hits=[
            LogHit(
                id="1",
                index="app",
                timestamp=datetime(2026, 1, 1, tzinfo=UTC),
                message="orders checkout failed",
                tenant_id="t",
                fields={},
            )
        ]
    )
    uni = catalog or ScriptedCatalog(
        TableSchema(
            table_ref=TableRef(datasource_id="shop", table_name="orders"),
            columns=(),
            primary_key=(),
            foreign_keys=(),
        ),
        tenant_id="t",
        datasource_id="shop",
    )
    from inquest.runtime.diagnostics import DiagnosticRunner

    resolved_grants = grants or AllowAllGrants()
    source = _catalog_source()
    corpus = _corpus()
    if configs:
        corpus = corpus.model_copy(update={"configs": tuple(configs)})
    runner = DiagnosticRunner(
        resolved_grants,
        uni,
        CodeFactsService(),
        {"shop": ScriptedMcpQuery({"a": 1})},
        {"shop": "crystal-it"},
        ScriptedQueryBank(),
        DiagnosticQueryConfig(),
    )
    return GatewayProviders(
        grants=resolved_grants,
        code_search=CodeSearchService(),
        code_facts=CodeFactsService(),
        code_tables=CodeTableLinkService(),
        log_search=logs,
        catalog=uni,
        corpus=corpus,
        scope=_scope(),
        table_datasource_id=config_table_ds,
        log_index=log_index,
        catalog_sources=(source,),
        diagnostic=runner,
        diagnostic_sources=(source,),
        config=config,
    )


def test_fanout_joins_families_round_robin() -> None:
    """One row per family interleaves in consult order with no misses."""
    gateway = FannedOutEvidenceGateway(
        _providers(
            config=ScriptedConfigSnapshots(),
            configs=(
                CodeConfigDocument(
                    path="application.yaml",
                    text="orders:\n  limit: 25\ndb:\n  password: s3cret\n",
                ),
            ),
        )
    )
    result = asyncio.run(gateway.retrieve(EvidenceRequest(tenant_id="t", query="orders")))
    assert result.total == 6
    assert result.misses == ()
    assert [row.source for row in result.entries] == [
        EvidenceSource.CODE,
        EvidenceSource.TABLE,
        EvidenceSource.CATALOG,
        EvidenceSource.CONFIG,
        EvidenceSource.LOG,
        EvidenceSource.ROW,
    ]
    assert all(row.tenant_id == "t" for row in result.entries)
    config_rows = [row for row in result.entries if row.source is EvidenceSource.CONFIG]
    assert config_rows and all(row.datasource_id == "checkout" for row in config_rows)
    assert all(":" in row.ref for row in config_rows)


def _config_providers(grants=None, config=None, configs=()):  # type: ignore[no-untyped-def]
    """Providers with a config corpus for the CONFIG collector tests."""
    return _providers(
        grants=grants,
        config=ScriptedConfigSnapshots() if config is None else config,
        configs=configs
        or (
            CodeConfigDocument(
                path="application.yaml",
                text="server:\n  port: 8080\ndb:\n  password: s3cret\n",
            ),
        ),
    )


def test_config_family_serves_redacted_entries() -> None:
    """CONFIG rows cite path:key refs; secret-shaped values arrive masked."""
    gateway = FannedOutEvidenceGateway(_config_providers())
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.CONFIG,)))
    )
    assert result.misses == ()
    assert result.entries
    by_ref = {row.ref: row.snippet for row in result.entries}
    assert by_ref["application.yaml:db.password"] == "***"
    assert by_ref["application.yaml:server.port"] == "8080"
    assert all(row.datasource_id == "checkout" for row in result.entries)


def test_config_grant_refusal_becomes_miss() -> None:
    """Denied config rows report ungranted while the pull stays a 200-shaped miss."""
    gateway = FannedOutEvidenceGateway(_config_providers(grants=DenyAllGrants()))
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.CONFIG,)))
    )
    assert result.entries == ()
    assert len(result.misses) == 1
    assert result.misses[0].source is EvidenceSource.CONFIG
    assert result.misses[0].reason is MissReasonCode.UNGRANTED


def test_config_missing_store_reports_unconfigured() -> None:
    """No snapshot store wired is a typed miss, never silent absence."""
    gateway = FannedOutEvidenceGateway(_providers())
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.CONFIG,)))
    )
    assert result.entries == ()
    assert len(result.misses) == 1
    assert result.misses[0].reason is MissReasonCode.UNCONFIGURED


def test_config_empty_corpus_reports_empty() -> None:
    """A checkout without config files misses empty instead of capturing junk."""
    gateway = FannedOutEvidenceGateway(_providers(config=ScriptedConfigSnapshots(), configs=()))
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.CONFIG,)))
    )
    assert result.entries == ()
    assert len(result.misses) == 1
    assert result.misses[0].reason is MissReasonCode.EMPTY


def test_config_store_failure_becomes_miss() -> None:
    """A failing snapshot store fails the family closed, never the pull."""
    from inquest.runtime.config_store import ConfigSnapshotError, ConfigSnapshotPort

    class _FailingStore:
        def capture(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise ConfigSnapshotError("boom")

        def get(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise ConfigSnapshotError("boom")

        def diff(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise ConfigSnapshotError("boom")

        def promote(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise ConfigSnapshotError("boom")

        async def acapture(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise ConfigSnapshotError("boom")

        async def aget(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise ConfigSnapshotError("boom")

        async def adiff(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise ConfigSnapshotError("boom")

        async def apromote(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise ConfigSnapshotError("boom")

    providers = _config_providers(config=_FailingStore())
    assert isinstance(providers.config, ConfigSnapshotPort)
    gateway = FannedOutEvidenceGateway(providers)
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.CONFIG,)))
    )
    assert result.entries == ()
    assert len(result.misses) == 1
    assert result.misses[0].source is EvidenceSource.CONFIG
    assert result.misses[0].reason is MissReasonCode.UNAVAILABLE


def test_config_diff_is_filtered_by_per_key_grants() -> None:
    """A denied config key cannot leak through the diff side channel."""

    class _PartialGrants(AllowAllGrants):
        def check(self, tenant_id, capability, datasource_id, resource):  # type: ignore[no-untyped-def]
            verdict = super().check(tenant_id, capability, datasource_id, resource)
            if capability == "config.read" and resource.endswith("server.port"):
                from inquest.profiles.grants import GrantReason, GrantVerdict

                return GrantVerdict(allow=False, reason=GrantReason.NO_MATCH)
            return verdict

    gateway = FannedOutEvidenceGateway(_config_providers(grants=_PartialGrants()))
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.CONFIG,)))
    )
    assert result.config_diff is None or all(
        flip.key != "server.port" for flip in result.config_diff.flips
    )


def test_code_grant_refusal_becomes_miss() -> None:
    """Refused code family reports ungranted while other families still serve."""
    gateway = FannedOutEvidenceGateway(_providers(grants=DenyAllGrants()))
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.CODE,)))
    )
    assert result.entries == ()
    assert len(result.misses) == 1
    assert result.misses[0].source is EvidenceSource.CODE
    assert result.misses[0].reason is MissReasonCode.UNGRANTED


def test_log_grant_refusal_becomes_miss() -> None:
    """Refused log family reports ungranted without failing the pull."""
    gateway = FannedOutEvidenceGateway(_providers(grants=DenyAllGrants()))
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.LOG,)))
    )
    assert result.entries == ()
    assert result.misses[0].reason is MissReasonCode.UNGRANTED


def test_table_grant_refusal_becomes_miss() -> None:
    """Refused tables report ungranted when no table passes the grant."""
    gateway = FannedOutEvidenceGateway(_providers(grants=DenyAllGrants()))
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.TABLE,)))
    )
    assert result.entries == ()
    assert result.misses[0].reason is MissReasonCode.UNGRANTED


def test_provider_failure_becomes_miss_not_error() -> None:
    """Unavailable log adapter yields a miss; the pull itself succeeds."""

    class _FailingLogs:
        async def search(self, request: LogSearchRequest) -> LogSearchResult:
            _ = request
            raise ResiliencyError(FailureKind.UNAVAILABLE, "down")

    gateway = FannedOutEvidenceGateway(_providers(log_search=_FailingLogs()))  # type: ignore[arg-type]
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.LOG,)))
    )
    assert result.entries == ()
    assert result.misses[0].reason is MissReasonCode.UNAVAILABLE


def test_rate_limited_maps_to_miss() -> None:
    """Rate-limited adapter surfaces its kind as the miss reason."""

    class _ThrottledLogs:
        async def search(self, request: LogSearchRequest) -> LogSearchResult:
            _ = request
            raise ResiliencyError(FailureKind.RATE_LIMITED, "slow down")

    gateway = FannedOutEvidenceGateway(_providers(log_search=_ThrottledLogs()))  # type: ignore[arg-type]
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.LOG,)))
    )
    assert result.misses[0].reason is MissReasonCode.RATE_LIMITED


def test_timeout_becomes_miss() -> None:
    """Slow family exceeding the deadline reports timeout."""

    class _SlowLogs:
        async def search(self, request: LogSearchRequest) -> LogSearchResult:
            _ = request
            await asyncio.sleep(0.5)
            return LogSearchResult(hits=[], total=0)

    providers = _providers(log_search=_SlowLogs())  # type: ignore[arg-type]
    gateway = FannedOutEvidenceGateway(providers, EvidenceGatewayConfig(provider_timeout_s=0.01))
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.LOG,)))
    )
    assert result.entries == ()
    assert result.misses[0].reason is MissReasonCode.TIMEOUT


def test_datasource_filter_scopes_families() -> None:
    """Datasource ids select families; excluded code reports empty."""
    gateway = FannedOutEvidenceGateway(_providers())
    result = asyncio.run(gateway.retrieve(EvidenceRequest(tenant_id="t", datasource_ids=("shop",))))
    by_source = {row.source for row in result.entries}
    assert EvidenceSource.TABLE in by_source
    assert EvidenceSource.CATALOG in by_source
    code_misses = [m for m in result.misses if m.source is EvidenceSource.CODE]
    assert code_misses and code_misses[0].reason is MissReasonCode.EMPTY


def test_truncation_marks_limitation() -> None:
    """Ceilings cut the interleaved page and say so with the full count kept."""
    gateway = FannedOutEvidenceGateway(_providers(), EvidenceGatewayConfig(max_limit=1))
    result = asyncio.run(gateway.retrieve(EvidenceRequest(tenant_id="t", limit=10, query="orders")))
    assert len(result.entries) == 1
    assert result.total == 5
    assert result.truncated is True
    assert result.limitation_code is not None


def test_family_completeness_does_not_bleed_between_families() -> None:
    """A truncated log does not make complete catalog rows lower bounds."""

    class _TruncatedLogs:
        async def search(self, request: LogSearchRequest) -> LogSearchResult:
            _ = request
            return LogSearchResult(
                hits=[
                    LogHit(
                        id="1",
                        index="app",
                        timestamp=datetime(2026, 1, 1, tzinfo=UTC),
                        message="orders checkout failed",
                        tenant_id="t",
                        fields={},
                    )
                ],
                total=2,
                truncated=True,
            )

    gateway = FannedOutEvidenceGateway(
        _providers(log_search=_TruncatedLogs()),
    )
    result = asyncio.run(
        gateway.retrieve(
            EvidenceRequest(
                tenant_id="t",
                sources=(EvidenceSource.LOG, EvidenceSource.CATALOG, EvidenceSource.CODE),
                query="orders",
            )
        )
    )
    completeness = {item.source: item for item in result.completeness}
    assert completeness[EvidenceSource.LOG].kind.value == "lower_bound"
    assert completeness[EvidenceSource.LOG].has_more is True
    assert completeness[EvidenceSource.CATALOG].kind.value == "exact"
    assert completeness[EvidenceSource.CATALOG].has_more is False
    assert completeness[EvidenceSource.CODE].kind.value == "unknown"
    assert completeness[EvidenceSource.CODE].has_more is None


def test_gateway_ceiling_truncates_page_without_claiming_provider_more() -> None:
    """The gateway ceiling is aggregate truncation, not provider completeness."""
    gateway = FannedOutEvidenceGateway(_providers(), EvidenceGatewayConfig(max_limit=1))
    result = asyncio.run(
        gateway.retrieve(
            EvidenceRequest(tenant_id="t", sources=(EvidenceSource.CATALOG,), query="orders")
        )
    )
    assert result.truncated is True
    assert result.completeness[0].kind.value == "exact"
    assert result.completeness[0].has_more is False


def test_builder_exposes_port_and_ledger() -> None:
    """Builder returns the port; budgeted wrapper records rows without changing pages."""
    ledger = InMemoryLedger()
    gateway = build_fanned_out_gateway(_providers(), ledger=ledger)
    assert isinstance(gateway, EvidenceGatewayPort)
    assert isinstance(gateway, FannedOutEvidenceGateway)
    result = asyncio.run(gateway.retrieve(EvidenceRequest(tenant_id="t", query="orders")))
    assert result.total == 5
    assert len(ledger.entries) == 1
    entry: BudgetEntry = ledger.entries[0]
    assert entry.operation == "evidence.retrieve"
    assert entry.ok is True
    assert entry.rows == 5


def test_empty_catalog_sources_report_unconfigured() -> None:
    """No catalog sources wired is a configuration miss, not an empty catalog."""
    base = _providers()
    providers = GatewayProviders(
        grants=base.grants,
        code_search=base.code_search,
        code_facts=base.code_facts,
        code_tables=base.code_tables,
        log_search=base.log_search,
        catalog=base.catalog,
        corpus=base.corpus,
        scope=base.scope,
        table_datasource_id=base.table_datasource_id,
        log_index=base.log_index,
        catalog_sources=(),
    )
    gateway = FannedOutEvidenceGateway(providers)
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.CATALOG,)))
    )
    assert result.entries == ()
    assert result.misses[0].reason is MissReasonCode.UNCONFIGURED


def test_auth_failure_maps_to_miss() -> None:
    """Credentials failure blocks the leg as a typed miss, never an error."""
    from inquest.foundation.resiliency import AuthFailedError

    class _DeniedLogs:
        async def search(self, request: LogSearchRequest) -> LogSearchResult:
            _ = request
            raise AuthFailedError("bad credentials")

    gateway = FannedOutEvidenceGateway(_providers(log_search=_DeniedLogs()))  # type: ignore[arg-type]
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.LOG,)))
    )
    assert result.misses[0].reason is MissReasonCode.AUTH_FAILED


def test_request_validation() -> None:
    """Tenant identity stays mandatory through the fanned-out path."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        EvidenceRequest(tenant_id="", query="x")


def test_catalog_allowlist_scopes_live_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gateway allowlist reaches the catalog request, cutting full-catalog cost."""
    from inquest.runtime.db import (
        DatabaseCatalogService,
        InMemoryCatalogStore,
        ReflectedColumn,
        ReflectedTable,
    )

    seen: list[object] = []

    async def _fake_reflect(
        source: DatasourceRef,
        table_allowlist: tuple[str, ...] | None = None,
        count_timeout_s: float | None = None,
        count_budget_s: float | None = None,
    ) -> list[ReflectedTable]:
        seen.append(source.datasource_id)
        _ = (table_allowlist, count_timeout_s, count_budget_s)
        columns = (ReflectedColumn(name="id", data_type="INTEGER", nullable=False),)
        return [
            ReflectedTable(name="orders", columns=columns),
            ReflectedTable(name="product", columns=columns),
            ReflectedTable(name="audit_log", columns=columns),
        ]

    service = DatabaseCatalogService(AllowAllGrants(), InMemoryCatalogStore())
    monkeypatch.setattr(service, "_reflect", _fake_reflect)
    base = _providers(catalog=service)
    providers = GatewayProviders(
        grants=base.grants,
        code_search=base.code_search,
        code_facts=base.code_facts,
        code_tables=base.code_tables,
        log_search=base.log_search,
        catalog=service,
        corpus=base.corpus,
        scope=base.scope,
        table_datasource_id=base.table_datasource_id,
        log_index=base.log_index,
        catalog_sources=base.catalog_sources,
        catalog_table_allowlist=("orders",),
    )
    gateway = FannedOutEvidenceGateway(providers)
    result = asyncio.run(
        gateway.retrieve(
            EvidenceRequest(tenant_id="t", query="", sources=(EvidenceSource.CATALOG,))
        )
    )
    assert seen == ["shop"]
    assert [row.ref for row in result.entries] == ["orders"]


def test_row_family_joins_planned_rows() -> None:
    """Wired diagnostic plans orders and returns its rows as ROW evidence."""
    gateway = FannedOutEvidenceGateway(_providers())
    result = asyncio.run(
        gateway.retrieve(
            EvidenceRequest(tenant_id="t", query="orders", sources=(EvidenceSource.ROW,))
        )
    )
    assert result.entries
    assert all(row.source is EvidenceSource.ROW for row in result.entries)
    assert result.misses == ()


def test_row_family_empty_without_question() -> None:
    """An empty query plans nothing: a miss, not an error."""
    gateway = FannedOutEvidenceGateway(_providers())
    result = asyncio.run(
        gateway.retrieve(EvidenceRequest(tenant_id="t", query="", sources=(EvidenceSource.ROW,)))
    )
    assert result.entries == ()
    assert len(result.misses) == 1
    assert result.misses[0].source is EvidenceSource.ROW
    assert result.misses[0].reason is MissReasonCode.EMPTY


def test_row_family_grant_refusal_becomes_miss() -> None:
    """A refused diagnostic table follows the family miss contract."""

    gateway = FannedOutEvidenceGateway(_providers(grants=DenyAllGrants()))
    result = asyncio.run(
        gateway.retrieve(
            EvidenceRequest(tenant_id="t", query="orders", sources=(EvidenceSource.ROW,))
        )
    )
    assert result.entries == ()
    assert result.misses[0].reason is MissReasonCode.UNGRANTED


def test_row_family_exhaustion_becomes_miss() -> None:
    """Spent retry budget records an unavailable family miss."""
    from inquest.runtime.diagnostics import DiagnosticRunner

    base = _providers()
    failing_port = FailingMcpQuery()
    runner = DiagnosticRunner(
        base.grants,
        base.catalog,
        base.code_facts,
        {"shop": failing_port},  # type: ignore[dict-item]
        {"shop": "crystal-it"},
        ScriptedQueryBank(),
        DiagnosticQueryConfig(max_attempts=2, base_delay_s=0.0, jitter_s=0.0),
    )
    providers = GatewayProviders(
        grants=base.grants,
        code_search=base.code_search,
        code_facts=base.code_facts,
        code_tables=base.code_tables,
        log_search=base.log_search,
        catalog=base.catalog,
        corpus=base.corpus,
        scope=base.scope,
        table_datasource_id=base.table_datasource_id,
        log_index=base.log_index,
        catalog_sources=base.catalog_sources,
        diagnostic=runner,
        diagnostic_sources=base.catalog_sources,
    )
    gateway = FannedOutEvidenceGateway(providers)
    result = asyncio.run(
        gateway.retrieve(
            EvidenceRequest(tenant_id="t", query="orders", sources=(EvidenceSource.ROW,))
        )
    )
    assert result.misses[0].reason is MissReasonCode.UNAVAILABLE
    assert failing_port.executed


def test_hinted_sources_consult_in_rank_order() -> None:
    """Hinted catalog sources first in rank order; unknown ids ignored, rest keep order."""
    from inquest.evidence.fanout import order_hinted_sources
    from inquest.routing.model import ScopeHint

    def _source(datasource_id: str) -> DatasourceRef:
        return DatasourceRef(
            datasource_id=datasource_id,
            dialect=DatabaseDialect.POSTGRESQL,
            dsn=SecretStr("postgresql+asyncpg://u:p@localhost/db"),
        )

    sources = [_source("a"), _source("b"), _source("c")]
    hints = (
        ScopeHint(datasource_id="c", rank=2, reason="ref:x"),
        ScopeHint(datasource_id="b", rank=1, reason="name:b"),
        ScopeHint(datasource_id="ghost", rank=1, reason="name:ghost"),
    )
    assert [s.datasource_id for s in order_hinted_sources(sources, hints)] == ["b", "c", "a"]
    assert [s.datasource_id for s in order_hinted_sources(sources, ())] == ["a", "b", "c"]


def test_row_hints_reorder_diagnostic_sources() -> None:
    """ROW uses the same advisory ordering policy as catalog collection."""
    from inquest.routing.model import ScopeHint

    base = _providers()
    seen: list[tuple[str, ...]] = []
    assert base.diagnostic is not None
    original = base.diagnostic.ask

    async def record(*args, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(tuple(source.datasource_id for source in kwargs["sources"]))
        return await original(*args, **kwargs)

    base.diagnostic.ask = record  # type: ignore[method-assign]
    gateway = FannedOutEvidenceGateway(base)
    asyncio.run(
        gateway.retrieve(
            EvidenceRequest(
                tenant_id="t",
                query="orders",
                sources=(EvidenceSource.ROW,),
                scope_hints=(ScopeHint(datasource_id="shop", rank=1, reason="name:shop"),),
            )
        )
    )
    assert seen == [("shop",)]
