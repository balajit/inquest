"""Fanned-out evidence gateway. Live C05/C06 adapters behind the gateway port.

Collects each provider family concurrently with a per-family deadline, maps
provider failures to misses (never errors), and interleaves rows round-robin
in selector order because family scores are incomparable.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from inquest.code_intel.facts import CodeFactsPort, CodeFactsRequest
from inquest.code_intel.model import RevisionScope, TableSchema
from inquest.code_intel.search import CodeSearchPort, CodeSearchRequest
from inquest.code_intel.tables import CodeTableLinkPort, CodeTableLinkRequest
from inquest.evidence.config import EvidenceGatewayConfig
from inquest.evidence.model import (
    EvidenceGatewayPort,
    EvidenceRequest,
    EvidenceResult,
    EvidenceRow,
    EvidenceSource,
    MissedSource,
)
from inquest.evidence.selector import select_sources
from inquest.foundation.decoration import budgeted
from inquest.foundation.decoration.interface import LedgerPort
from inquest.foundation.http.core.blocking import run_blocking
from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.mcp import McpExecutionError
from inquest.foundation.resiliency import FailureKind, ResiliencyError
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.grants import GrantPort
from inquest.routing.model import ScopeHint
from inquest.runtime.checkout import CheckoutCorpus
from inquest.runtime.db import (
    DatabaseCatalogPort,
    DatabaseCatalogRequest,
    DatasourceError,
    DatasourceRef,
    DatasourceRefusedError,
)
from inquest.runtime.diagnostics import DiagnosticQuestion, DiagnosticRunner
from inquest.runtime.logs import LogSearchError, LogSearchPort, LogSearchRequest

logger = get_logger(__name__)

_PROVIDER_ERRORS = (
    ResiliencyError,
    DatasourceError,
    DatasourceRefusedError,
    LogSearchError,
    TimeoutError,
    ConnectionError,
    OSError,
)


@dataclass(frozen=True)
class GatewayProviders:
    """Live adapters plus checkout context. Built once by the composition root."""

    grants: GrantPort
    code_search: CodeSearchPort
    code_facts: CodeFactsPort
    code_tables: CodeTableLinkPort
    log_search: LogSearchPort
    catalog: DatabaseCatalogPort
    corpus: CheckoutCorpus
    scope: RevisionScope
    table_datasource_id: str = "default"
    log_index: str = "app"
    catalog_sources: tuple[DatasourceRef, ...] = ()
    catalog_table_allowlist: tuple[str, ...] | None = None
    diagnostic: DiagnosticRunner | None = None
    diagnostic_sources: tuple[DatasourceRef, ...] = ()


def _keeps(ref: str, snippet: str, query: str) -> bool:
    """Substring filter over ref and snippet. Empty query keeps everything."""
    terms = query.lower().split()
    if not terms:
        return True
    haystack = f"{ref} {snippet}".lower()
    return all(term in haystack for term in terms)


def _table_snippet(table: TableSchema) -> str:
    """Column names as the citable excerpt. Empty tables cite their own name."""
    names = ", ".join(column.name for column in table.columns)
    return names if names else table.table_ref.table_name


def order_hinted_sources(
    sources: list[DatasourceRef], hints: tuple[ScopeHint, ...]
) -> list[DatasourceRef]:
    """Hinted sources first in rank order, then the rest in configured order.

    Unknown hint ids are ignored. Never narrows: the full configured set is
    always consulted, so hints change consult order, never admissibility.
    """
    by_id = {source.datasource_id: source for source in sources}
    seen: set[str] = set()
    ordered: list[DatasourceRef] = []
    for hint in sorted(hints, key=lambda hinted: hinted.rank):
        if hint.datasource_id in by_id and hint.datasource_id not in seen:
            ordered.append(by_id[hint.datasource_id])
            seen.add(hint.datasource_id)
    ordered.extend(source for source in sources if source.datasource_id not in seen)
    return ordered


def _miss_for(source: EvidenceSource, exc: BaseException, datasource_id: str = "") -> MissedSource:
    """Map a provider failure onto the miss vocabulary. Never raises."""
    if isinstance(exc, DatasourceRefusedError):
        return MissedSource(
            source=source,
            reason=f"ungranted:{exc.reason}",
            datasource_id=datasource_id,
        )
    if isinstance(exc, ResiliencyError):
        return MissedSource(source=source, reason=exc.kind.value, datasource_id=datasource_id)
    if isinstance(exc, TimeoutError):
        return MissedSource(source=source, reason="timeout", datasource_id=datasource_id)
    if isinstance(exc, DatasourceError | LogSearchError):
        return MissedSource(source=source, reason="unconfigured", datasource_id=datasource_id)
    return MissedSource(source=source, reason="unavailable", datasource_id=datasource_id)


class FannedOutEvidenceGateway:
    """Gateway port over live adapters. Failures become misses, never errors."""

    def __init__(
        self,
        providers: GatewayProviders,
        config: EvidenceGatewayConfig | None = None,
    ) -> None:
        self._providers = providers
        self._config = config or EvidenceGatewayConfig()

    @traced("evidence.code.collect")
    @timed("evidence.code.collect")
    async def _collect_code(
        self, request: EvidenceRequest
    ) -> tuple[list[EvidenceRow], MissedSource | None, bool]:
        """Search the checkout corpus. One grant check gates the whole family."""
        providers = self._providers
        repo_ref = providers.scope.repo_ref
        if request.datasource_ids is not None and repo_ref not in set(request.datasource_ids):
            return [], MissedSource(source=EvidenceSource.CODE, reason="empty"), False
        verdict = providers.grants.check(request.tenant_id, "code.read", repo_ref, "*")
        if not verdict.allow:
            logger.warning(
                "evidence code refused tenant_id=%s repo_ref=%s reason=%s",
                request.tenant_id,
                repo_ref,
                verdict.reason.value,
            )
            return (
                [],
                MissedSource(
                    source=EvidenceSource.CODE,
                    reason=f"ungranted:{verdict.reason.value}",
                    datasource_id=repo_ref,
                ),
                False,
            )
        try:
            result = await asyncio.wait_for(
                run_blocking(
                    providers.code_search.search,
                    CodeSearchRequest(
                        scope=providers.scope,
                        query=request.query,
                        documents=list(providers.corpus.documents),
                        limit=request.limit,
                    ),
                ),
                timeout=self._config.provider_timeout_s,
            )
        except _PROVIDER_ERRORS as exc:
            logger.warning(
                "evidence code failed tenant_id=%s kind=%s",
                request.tenant_id,
                type(exc).__name__,
                exc_info=True,
            )
            return [], _miss_for(EvidenceSource.CODE, exc, repo_ref), False
        rows = [
            EvidenceRow(
                tenant_id=request.tenant_id,
                source=EvidenceSource.CODE,
                datasource_id=repo_ref,
                ref=hit.path,
                snippet=hit.snippet,
                score=hit.score,
            )
            for hit in result.hits
        ]
        if not rows:
            return [], MissedSource(source=EvidenceSource.CODE, reason="empty"), False
        return rows, None, False

    @traced("evidence.table.collect")
    @timed("evidence.table.collect")
    async def _collect_table(
        self, request: EvidenceRequest
    ) -> tuple[list[EvidenceRow], MissedSource | None, bool]:
        """Link static DDL against code operations. Per-table grants gate rows."""
        providers = self._providers
        table_ds = providers.table_datasource_id
        if request.datasource_ids is not None and table_ds not in set(request.datasource_ids):
            return [], MissedSource(source=EvidenceSource.TABLE, reason="empty"), False
        try:
            facts = await asyncio.wait_for(
                run_blocking(
                    providers.code_facts.resolve,
                    CodeFactsRequest(
                        scope=providers.scope,
                        documents=list(providers.corpus.facts_docs),
                        datasource_id=table_ds,
                    ),
                ),
                timeout=self._config.provider_timeout_s,
            )
            linked = await asyncio.wait_for(
                run_blocking(
                    providers.code_tables.link,
                    CodeTableLinkRequest(
                        scope=providers.scope,
                        ddl_documents=list(providers.corpus.ddl_docs),
                        operations=facts.db_operations,
                        datasource_id=table_ds,
                    ),
                ),
                timeout=self._config.provider_timeout_s,
            )
        except _PROVIDER_ERRORS as exc:
            logger.warning(
                "evidence table failed tenant_id=%s kind=%s",
                request.tenant_id,
                type(exc).__name__,
                exc_info=True,
            )
            return [], _miss_for(EvidenceSource.TABLE, exc, table_ds), False
        matched = [
            table
            for table in linked.tables
            if _keeps(
                table.table_ref.table_name,
                _table_snippet(table),
                request.query,
            )
        ]
        if not matched:
            return [], MissedSource(source=EvidenceSource.TABLE, reason="empty"), False
        allowed: list[EvidenceRow] = []
        refused: list[str] = []
        refused_reason = ""
        for table in matched:
            verdict = providers.grants.check(
                request.tenant_id, "db.read", table_ds, table.table_ref.table_name
            )
            if verdict.allow:
                allowed.append(
                    EvidenceRow(
                        tenant_id=request.tenant_id,
                        source=EvidenceSource.TABLE,
                        datasource_id=table_ds,
                        ref=table.table_ref.table_name,
                        snippet=_table_snippet(table),
                    )
                )
            else:
                refused.append(table.table_ref.table_name)
                if not refused_reason:
                    refused_reason = verdict.reason.value
        if not allowed:
            logger.warning(
                "evidence table refused tenant_id=%s names=%s reason=%s",
                request.tenant_id,
                bounded(refused),
                refused_reason,
            )
            return (
                [],
                MissedSource(
                    source=EvidenceSource.TABLE,
                    reason=f"ungranted:{refused_reason}",
                    datasource_id=table_ds,
                ),
                False,
            )
        if refused:
            logger.warning(
                "evidence table partial tenant_id=%s refused=%s kept=%d",
                request.tenant_id,
                bounded(refused),
                len(allowed),
            )
        return allowed, None, False

    @traced("evidence.catalog.collect")
    @timed("evidence.catalog.collect")
    async def _collect_catalog(
        self, request: EvidenceRequest
    ) -> tuple[list[EvidenceRow], MissedSource | None, bool]:
        """Capture live catalogs per configured source. Service gates per table."""
        providers = self._providers
        if not providers.catalog_sources:
            return [], MissedSource(source=EvidenceSource.CATALOG, reason="unconfigured"), False
        wanted = set(request.datasource_ids) if request.datasource_ids is not None else None
        sources = order_hinted_sources(
            [
                source
                for source in providers.catalog_sources
                if wanted is None or source.datasource_id in wanted
            ],
            request.scope_hints,
        )
        if not sources:
            return [], MissedSource(source=EvidenceSource.CATALOG, reason="empty"), False
        rows: list[EvidenceRow] = []
        truncated = False
        first_failure: MissedSource | None = None
        for source in sources:
            try:
                captured = await asyncio.wait_for(
                    providers.catalog.capture(
                        DatabaseCatalogRequest(
                            tenant_id=request.tenant_id,
                            source=source,
                            table_allowlist=providers.catalog_table_allowlist,
                            max_tables=request.limit,
                        )
                    ),
                    timeout=self._config.provider_timeout_s,
                )
            except _PROVIDER_ERRORS as exc:
                logger.warning(
                    "evidence catalog failed tenant_id=%s datasource_id=%s kind=%s",
                    request.tenant_id,
                    source.datasource_id,
                    type(exc).__name__,
                    exc_info=True,
                )
                if first_failure is None:
                    first_failure = _miss_for(EvidenceSource.CATALOG, exc, source.datasource_id)
                continue
            truncated = truncated or captured.truncated
            for table in captured.tables:
                snippet = _table_snippet(table)
                if not _keeps(table.table_ref.table_name, snippet, request.query):
                    continue
                rows.append(
                    EvidenceRow(
                        tenant_id=request.tenant_id,
                        source=EvidenceSource.CATALOG,
                        datasource_id=source.datasource_id,
                        ref=table.table_ref.table_name,
                        snippet=snippet,
                    )
                )
        if not rows:
            if first_failure is not None:
                return [], first_failure, truncated
            return [], MissedSource(source=EvidenceSource.CATALOG, reason="empty"), truncated
        return rows, None, truncated

    @traced("evidence.log.collect")
    @timed("evidence.log.collect")
    async def _collect_log(
        self, request: EvidenceRequest
    ) -> tuple[list[EvidenceRow], MissedSource | None, bool]:
        """Search tenant logs. One grant check gates the whole family."""
        providers = self._providers
        index = providers.log_index
        if request.datasource_ids is not None and index not in set(request.datasource_ids):
            return [], MissedSource(source=EvidenceSource.LOG, reason="empty"), False
        verdict = providers.grants.check(request.tenant_id, "log.read", index, "*")
        if not verdict.allow:
            logger.warning(
                "evidence log refused tenant_id=%s index=%s reason=%s",
                request.tenant_id,
                index,
                verdict.reason.value,
            )
            return (
                [],
                MissedSource(
                    source=EvidenceSource.LOG,
                    reason=f"ungranted:{verdict.reason.value}",
                    datasource_id=index,
                ),
                False,
            )
        try:
            result = await asyncio.wait_for(
                providers.log_search.search(
                    LogSearchRequest(
                        tenant_id=request.tenant_id,
                        index=index,
                        query=request.query,
                        limit=request.limit,
                    )
                ),
                timeout=self._config.provider_timeout_s,
            )
        except _PROVIDER_ERRORS as exc:
            logger.warning(
                "evidence log failed tenant_id=%s kind=%s",
                request.tenant_id,
                type(exc).__name__,
                exc_info=True,
            )
            return [], _miss_for(EvidenceSource.LOG, exc, index), False
        rows = [
            EvidenceRow(
                tenant_id=request.tenant_id,
                source=EvidenceSource.LOG,
                datasource_id=index,
                ref=f"{hit.index}:{hit.id}",
                snippet=hit.message,
            )
            for hit in result.hits
        ]
        if not rows:
            return [], MissedSource(source=EvidenceSource.LOG, reason="empty"), False
        return rows, None, result.truncated

    @traced("evidence.row.collect")
    @timed("evidence.row.collect")
    async def _collect_row(
        self, request: EvidenceRequest
    ) -> tuple[list[EvidenceRow], MissedSource | None, bool]:
        """Run diagnostic SQL against live databases. Failures raise, never degrade.

        Unlike every other family, this collector never returns a miss for a
        failed query: retryable kinds retry to budget, then the typed failure
        propagates and fails the pull. Empty (zero rows) stays a valid miss.
        """
        providers = self._providers
        runner = providers.diagnostic
        if runner is None:
            return [], MissedSource(source=EvidenceSource.ROW, reason="unconfigured"), False
        wanted = set(request.datasource_ids) if request.datasource_ids is not None else None
        sources = [
            source
            for source in providers.diagnostic_sources
            if wanted is None or source.datasource_id in wanted
        ]
        if not sources:
            return [], MissedSource(source=EvidenceSource.ROW, reason="empty"), False
        deadline = runner.timeout_budget_for(len(sources))
        try:
            result = await asyncio.wait_for(
                runner.ask(
                    DiagnosticQuestion(
                        tenant_id=request.tenant_id,
                        datasource_id=sources[0].datasource_id,
                        query_terms=tuple(request.query.lower().split()),
                    ),
                    corpus=providers.corpus,
                    scope=providers.scope,
                    sources=sources,
                    row_limit=request.limit,
                    table_allowlist=providers.catalog_table_allowlist,
                ),
                timeout=deadline,
            )
        except McpExecutionError as exc:
            raise ResiliencyError(
                FailureKind.UNAVAILABLE, f"diagnostic query failed: {exc}"
            ) from exc
        except TimeoutError as exc:
            raise ResiliencyError(
                FailureKind.TIMEOUT, "diagnostic row collection timed out"
            ) from exc
        rows = [
            EvidenceRow(
                tenant_id=request.tenant_id,
                source=EvidenceSource.ROW,
                datasource_id=row.datasource_id,
                ref=row.ref,
                snippet=row.snippet,
            )
            for row in result.rows
        ]
        if not rows:
            return [], MissedSource(source=EvidenceSource.ROW, reason="empty"), False
        return rows, None, result.truncated

    @traced("evidence.retrieve")
    @timed("evidence.retrieve")
    async def retrieve(self, request: EvidenceRequest) -> EvidenceResult:
        """Fan out to families concurrently, interleave rows, apply ceilings."""
        logger.debug(
            "evidence fanout requested tenant_id=%s sources=%s query_chars=%d limit=%d hints=%d",
            request.tenant_id,
            ",".join(sorted(s.value for s in request.sources))
            if request.sources is not None
            else "default",
            len(request.query),
            request.limit,
            len(request.scope_hints),
        )
        order = select_sources(request.sources)
        collectors = {
            EvidenceSource.CODE: self._collect_code,
            EvidenceSource.TABLE: self._collect_table,
            EvidenceSource.CATALOG: self._collect_catalog,
            EvidenceSource.LOG: self._collect_log,
            EvidenceSource.ROW: self._collect_row,
        }
        outcomes = await asyncio.gather(*(collectors[source](request) for source in order))
        by_source: dict[EvidenceSource, list[EvidenceRow]] = {}
        misses: list[MissedSource] = []
        family_truncated = False
        for source, outcome in zip(order, outcomes, strict=True):
            rows, miss, truncated = outcome
            by_source[source] = rows
            family_truncated = family_truncated or truncated
            if miss is not None:
                misses.append(miss)
        interleaved: list[EvidenceRow] = []
        depth = max((len(by_source[source]) for source in order), default=0)
        for index in range(depth):
            for source in order:
                family_rows = by_source[source]
                if index < len(family_rows):
                    interleaved.append(family_rows[index])
        size = min(request.limit, self._config.max_limit)
        total = len(interleaved)
        truncated = total > size or size != request.limit or family_truncated
        page = interleaved[:size] if size else []
        logger.info(
            "evidence fanout retrieved tenant_id=%s rows=%d misses=%d truncated=%s",
            request.tenant_id,
            len(page),
            len(misses),
            truncated,
        )
        return EvidenceResult(
            entries=tuple(page),
            total=total,
            truncated=truncated,
            limitation_code="truncated" if truncated else "",
            misses=tuple(misses),
        )


def build_fanned_out_gateway(
    providers: GatewayProviders,
    config: EvidenceGatewayConfig | None = None,
    ledger: LedgerPort | None = None,
) -> FannedOutEvidenceGateway:
    """Build the fanned-out gateway. Wraps retrieve with ledger accounting."""
    service = FannedOutEvidenceGateway(providers, config or EvidenceGatewayConfig())
    logger.info("evidence fanned-out gateway built families=code,table,catalog,log,row")
    if ledger is None:
        return service
    service.retrieve = budgeted(ledger, operation="evidence.retrieve")(service.retrieve)  # type: ignore[assignment]
    return service


__all__ = [
    "EvidenceGatewayPort",
    "FannedOutEvidenceGateway",
    "GatewayProviders",
    "build_fanned_out_gateway",
    "order_hinted_sources",
]
