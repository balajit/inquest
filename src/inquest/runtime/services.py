"""Runtime service builders. One builder per component; services grow per step."""

from __future__ import annotations

from collections.abc import Mapping

from inquest.code_intel.facts import CodeFactsPort
from inquest.foundation.decoration import budgeted
from inquest.foundation.decoration.interface import LedgerPort
from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import EnginePool
from inquest.profiles.grants import GrantPort
from inquest.runtime.config import DiagnosticQueryConfig, RuntimeConfig
from inquest.runtime.db import (
    CatalogSnapshotPort,
    DatabaseCatalogPort,
    DatabaseCatalogService,
    TableFailureStorePort,
)
from inquest.runtime.diagnostics import DiagnosticRunner
from inquest.runtime.elastic import ElasticLogSearchService, SearchCaller
from inquest.runtime.logs import InMemoryLogSearchService
from inquest.runtime.mcp import McpQueryPort
from inquest.runtime.persistence.stores import (
    DbCatalogStore,
    DbConfigSnapshotStore,
    DbQueryBankStore,
)
from inquest.runtime.querybank import QueryBankPort

logger = get_logger(__name__)


def build_runtime_services(
    config: RuntimeConfig | None = None,
) -> tuple[InMemoryLogSearchService]:
    """Build the runtime services. In-memory log search; no I/O."""
    logger.info("runtime services built services=log_search")
    return (InMemoryLogSearchService(config or RuntimeConfig()),)


def build_elastic_log_search_service(
    config: RuntimeConfig | None,
    caller: SearchCaller,
    ledger: LedgerPort | None = None,
) -> ElasticLogSearchService:
    """Build the elastic adapter. Wraps search with ledger accounting when given."""
    service = ElasticLogSearchService(config, caller)
    logger.info(
        "elastic log search built host_count=%d ledger=%s",
        len((config or RuntimeConfig()).hosts.split(",")),
        ledger is not None,
    )
    if ledger is None:
        return service
    original = service.search
    service.search = budgeted(ledger, operation="runtime.logs.search")(original)  # type: ignore[assignment]
    return service


def build_database_catalog_service(
    grants: GrantPort,
    snapshots: CatalogSnapshotPort,
    config: RuntimeConfig | None = None,
    failures: TableFailureStorePort | None = None,
) -> DatabaseCatalogService:
    """Build the catalog adapter over live catalogs with a snapshot store."""
    logger.info("database catalog service built")
    return DatabaseCatalogService(grants, snapshots, config or RuntimeConfig(), failures)


def build_db_database_catalog_service(
    pool: EnginePool,
    grants: GrantPort,
    config: RuntimeConfig | None = None,
) -> DatabaseCatalogService:
    """Build the catalog adapter backed by the investigations database."""
    from inquest.runtime.persistence.stores import DbTableFailureStore

    return build_database_catalog_service(
        grants, DbCatalogStore(pool), config, DbTableFailureStore(pool)
    )


def build_diagnostic_runner(
    grants: GrantPort,
    catalog: DatabaseCatalogPort,
    code_facts: CodeFactsPort,
    mcp_ports: Mapping[str, McpQueryPort],
    mcp_server_names: Mapping[str, str],
    bank: QueryBankPort,
    config: DiagnosticQueryConfig | None = None,
) -> DiagnosticRunner:
    """Build the diagnostic runner. Failures raise; empty stays a miss."""
    logger.info("diagnostic runner built families=row")
    return DiagnosticRunner(
        grants,
        catalog,
        code_facts,
        dict(mcp_ports),
        dict(mcp_server_names),
        bank,
        config or DiagnosticQueryConfig(),
    )


def build_db_query_bank_store(pool: EnginePool) -> DbQueryBankStore:
    """Build the query bank backed by the investigations database."""
    logger.info("query bank store built")
    return DbQueryBankStore(pool)


def build_config_snapshot_store(pool: EnginePool) -> DbConfigSnapshotStore:
    """Build the config snapshot store backed by the investigations database."""
    logger.info("config snapshot store built")
    return DbConfigSnapshotStore(pool)
