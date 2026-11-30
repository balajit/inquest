"""Dev server factory. All wiring lives here; bin/dev-serve is one uvicorn line.

Builds EdgeServices from live backends (postgres catalog snapshots, elastic
logs, fanned-out evidence over a checkout) exactly as the old dev script did,
and exposes a zero-argument factory for `uvicorn --factory ... --reload`.
Refuses non-local DSNs and missing credentials at import time, loudly.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import FastAPI

from inquest.operator.poller import PollerDeps, poller_loop
from inquest.runtime.persistence.stores import (
    DbCatalogStore,
    DbDatasourceErasure,
    DbSignalsStore,
    DbTableFailureStore,
    DbTableStatsStore,
)

_REPO_MARKERS = ("pyproject.toml",)


def _repo_root() -> Path:
    """Repo root by marker walk-up from this file, else the working directory."""
    here = Path(__file__).resolve()
    for parent in (here, *here.parents):
        if any((parent / marker).is_file() for marker in _REPO_MARKERS):
            return parent
    return Path.cwd()


def _load_env_file(path: str) -> None:
    """Minimal KEY=VALUE loader. Blank lines and # comments skipped."""
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if key and value and key not in os.environ:
            os.environ[key] = value


def _setting(name: str, default: str = "") -> str:
    """One env lookup. Empty means unset or explicitly blank."""
    return os.environ.get(name, default)


def _require_pg_credentials() -> tuple[str, str]:
    """Fail fast when the dev database credentials are absent."""
    user = _setting("INQUEST_DEV_PG_USER")
    password = _setting("INQUEST_DEV_PG_PASSWORD")
    if not user or not password:
        raise RuntimeError("missing INQUEST_DEV_PG_USER/INQUEST_DEV_PG_PASSWORD")
    return user, password


def _pg_dsn(user: str, password: str, db: str) -> str:
    return f"postgresql+asyncpg://{user}:{quote(password, safe='')}@127.0.0.1:5552/{db}"


def _require_local(dsn: str) -> None:
    """Dev guard: never point the dev server at a non-local database."""
    host = urlparse(dsn.replace("+asyncpg", "")).hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise RuntimeError(f"refusing non-local DSN host={host}")


def create_dev_app() -> FastAPI:
    """Build the edge app against dev backends. Uvicorn --factory entry point."""
    from aiolimiter import AsyncLimiter
    from elasticsearch import AsyncElasticsearch

    from inquest.code_intel.facts import CodeFactsService
    from inquest.code_intel.model import RevisionScope
    from inquest.code_intel.search import CodeSearchService
    from inquest.code_intel.tables import CodeTableLinkService
    from inquest.edge.app import create_app
    from inquest.edge.deps import EdgeServices
    from inquest.edge.operator_deps import BffServices, OperatorServices
    from inquest.evidence.fanout import GatewayProviders, build_fanned_out_gateway
    from inquest.foundation.http import ClientPool
    from inquest.foundation.logging import configure_logging, get_logger
    from inquest.foundation.logging.config import LoggingConfig
    from inquest.foundation.persistence import DatabaseName, EnginePool
    from inquest.foundation.persistence.core.base import InvestigationsBase, MetadataBase
    from inquest.foundation.secrets.bao import BaoConfig, BaoKvClient
    from inquest.operator.config import OperatorConfig
    from inquest.operator.persistence.stores import DbOperatorSecretStore, DbSignupStore
    from inquest.operator.services import build_operator_services
    from inquest.operator.sso import JwksCache
    from inquest.profiles.grants import Grant, GrantService
    from inquest.registry.persistence.stores import DbRepositoryRegistryStore
    from inquest.routing.signals import DbDatasourceSignalsReader
    from inquest.runtime.checkout import read_checkout
    from inquest.runtime.elastic import build_caller
    from inquest.runtime.services import (
        build_config_snapshot_store,
        build_db_database_catalog_service,
        build_elastic_log_search_service,
    )

    env_file = _setting("INV_ENV_FILE")
    if env_file and Path(env_file).is_file():
        _load_env_file(env_file)

    tenant = _setting("INQUEST_DEV_TENANT", "t")
    checkout = _setting("INQUEST_DEV_CHECKOUT", "tests/fixtures/c05/sample-python")
    repo_ref = _setting("INQUEST_DEV_REPO_REF", "dev")
    table_datasource = _setting("INQUEST_DEV_TABLE_DATASOURCE", "devdb")
    log_index = _setting("INQUEST_DEV_LOG_INDEX", "app")
    es_host = _setting("INQUEST_DEV_ES_HOST", "http://127.0.0.1:5660")

    user, password = _require_pg_credentials()
    metadata_dsn = _pg_dsn(user, password, "metadata")
    investigations_dsn = _pg_dsn(user, password, "investigations")
    _require_local(metadata_dsn)
    _require_local(investigations_dsn)

    configure_logging(LoggingConfig())
    logger = get_logger(__name__)

    grants = GrantService()
    for capability, datasource in (
        ("code.read", repo_ref),
        ("log.read", log_index),
        ("db.read", table_datasource),
        ("config.read", repo_ref),
    ):
        grants.issue(
            Grant(
                tenant_id=tenant,
                capability=capability,
                datasource_id=datasource,
                resource="*",
            )
        )

    pool = EnginePool(metadata_dsn=metadata_dsn, investigations_dsn=investigations_dsn)
    es_client = AsyncElasticsearch(es_host, request_timeout=10)
    http_pool = ClientPool()
    bao_config = BaoConfig.from_env()
    bao = BaoKvClient(http_pool.client("bao"), bao_config)
    if not bao_config.configured:
        logger.warning(
            "bao credential backend unconfigured; db secrets fail closed until "
            "INQUEST_BAO_ADDR and INQUEST_BAO_TOKEN are set"
        )
    root = _repo_root()

    try:
        corpus = read_checkout(root / checkout)
    except Exception as exc:
        raise RuntimeError(
            f"backend boot failed: {type(exc).__name__}: {exc} (hint: run bin/dev-up first)"
        ) from exc
    log_search = build_elastic_log_search_service(None, build_caller(es_client, 5.0))
    catalog = build_db_database_catalog_service(pool, grants)
    gateway = build_fanned_out_gateway(
        GatewayProviders(
            grants=grants,
            code_search=CodeSearchService(),
            code_facts=CodeFactsService(),
            code_tables=CodeTableLinkService(),
            log_search=log_search,
            catalog=catalog,
            corpus=corpus,
            scope=RevisionScope(repo_ref=repo_ref, revision="dev"),
            table_datasource_id=table_datasource,
            log_index=log_index,
            config=build_config_snapshot_store(pool),
        )
    )
    services = EdgeServices(
        code_search=CodeSearchService(),
        log_search=log_search,
        catalog=catalog,
        evidence=gateway,
        checkout_root=root / checkout,
        signals=DbSignalsStore(pool),
        erasure=DbDatasourceErasure(pool),
        datasource_signals=DbDatasourceSignalsReader(DbSignalsStore(pool), DbCatalogStore(pool)),
        grants=grants,
        failures=DbTableFailureStore(pool),
    )
    (
        tenant_store,
        user_store,
        membership_store,
        operator_store,
        _record_store,
        _application_store,
        _candidate_store,
        _credential_store,
        _datasource_store,
        _change_store,
    ) = build_operator_services(pool, bao=bao if bao_config.configured else None)
    from inquest.operator.persistence.stores import DbCloneRunStore, DbSweepRunStore

    operator_services = OperatorServices(
        operators=operator_store,
        tenants=tenant_store,
        users=user_store,
        memberships=membership_store,
        applications=_application_store,
        candidates=_candidate_store,
        datasources=_datasource_store,
        credentials=_credential_store,
        registry=DbRepositoryRegistryStore(pool),
        operator_secrets=DbOperatorSecretStore(pool),
        sweep_runs=DbSweepRunStore(pool),
        clone_runs=DbCloneRunStore(pool),
    )
    operator_config = OperatorConfig()
    session_secret = operator_config.session_secret
    if session_secret is None:
        raise RuntimeError(
            "missing INQUEST_OPERATOR_SESSION_SECRET: set it (or INV_ENV_FILE "
            "pointing at a local env file) so sessions survive restarts"
        )
    session_secret_bytes = session_secret.get_secret_value().encode("utf-8")
    bff_services = BffServices(
        operators=operator_store,
        tenants=tenant_store,
        users=user_store,
        memberships=membership_store,
        signup=DbSignupStore(pool),
        session_secret=session_secret_bytes,
        session_ttl_s=operator_config.session_ttl_s,
        ticket_ttl_s=operator_config.ticket_ttl_s,
        operator_secrets=DbOperatorSecretStore(pool),
        jwks=JwksCache(),
        limiter=AsyncLimiter(operator_config.signin_rate_per_minute, 60),
    )

    app = create_app(services, operator_services, bff_services)
    from inquest.operator.github import GitHubClient

    app.state.github_client = GitHubClient()
    from inquest.runtime.git_clone import GitCliCloner

    app.state.clone_port = GitCliCloner()
    poller_deps = PollerDeps(
        tenants=tenant_store,
        datasources=_datasource_store,
        credentials=_credential_store,
        snapshots=DbCatalogStore(pool),
        stats=DbTableStatsStore(pool),
        signals=DbSignalsStore(pool),
        verifier=_datasource_store,
        retention_days=operator_config.stats_retention_days,
        configs=build_config_snapshot_store(pool),
    )
    app.state.poller_deps = poller_deps

    @asynccontextmanager
    async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
        poller_task: asyncio.Task[None] | None = None
        try:
            from inquest.foundation.persistence.migration import (
                describe_drift,
                upgrade_chains_to_head,
            )

            os.environ["INQUEST_PERSISTENCE_METADATA_DSN"] = metadata_dsn
            os.environ["INQUEST_PERSISTENCE_INVESTIGATIONS_DSN"] = investigations_dsn
            for line in await describe_drift(pool):
                logger.warning("database drift detected drift=%s", line)
            await asyncio.to_thread(upgrade_chains_to_head)
            for name, base in (
                (DatabaseName.METADATA, MetadataBase),
                (DatabaseName.INVESTIGATIONS, InvestigationsBase),
            ):
                async with pool.engine(name).begin() as conn:
                    await conn.run_sync(base.metadata.create_all)
        except Exception as exc:
            from inquest.foundation.persistence.migration import describe_drift as _describe_drift

            drift = "; ".join(await _describe_drift(pool))
            raise RuntimeError(
                f"backend boot failed: {type(exc).__name__}: {exc} "
                f"(hint: run bin/dev-up first; drift: {drift or 'none detected'}; "
                f"if tables already match the models, verify then stamp the "
                f"applied revision, never stamp past migrations that create "
                f"missing tables)"
            ) from exc
        try:
            from inquest.operator.org_capture import sweep_ephemeral_checkouts
            from inquest.runtime.git_clone import clone_base as _clone_base

            sweep_ephemeral_checkouts(_clone_base())
        except Exception:
            logger.warning("ephemeral sweep at startup failed", exc_info=True)
        try:
            from inquest.operator.reconcile import reconcile_all_tenants

            await reconcile_all_tenants(operator_services)
        except Exception:
            logger.warning("run reconcile at startup failed", exc_info=True)
        try:
            poller_task = asyncio.create_task(
                poller_loop(
                    poller_deps,
                    operator_config.stats_tick_s,
                )
            )
            yield
        finally:
            if poller_task is not None:
                poller_task.cancel()
                with suppress(asyncio.CancelledError):
                    await poller_task
            await es_client.close()
            await http_pool.close_all()
            await pool.dispose()

    app.router.lifespan_context = _lifespan
    logger.info("dev edge serving tenant=%s checkout=%s", tenant, checkout)
    return app


__all__ = ["create_dev_app"]
