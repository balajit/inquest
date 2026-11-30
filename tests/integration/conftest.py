"""Integration fixtures: live server, scratch ES index, live PG probe, snapshot store.

Live backends are probed, never assumed: each fixture skips with a reason when
its backend is unreachable. The ES scratch index uses a uuid name and is always
deleted afterwards. PG is read-only except `inquest_it_*` scratch tables, which
are always dropped in a `finally` and never touch shared staging state.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "c05"
SHOP_REPO = FIXTURES / "sample-python"
SHOP_DDL = Path(__file__).resolve().parents[1] / "fixtures" / "c06" / "shop_schema.sql"

ES_HOST = "http://127.0.0.1:5660"
PG_DSN = "postgresql+asyncpg://iap:iap@127.0.0.1:5552/iap"
TENANT = "t"


@contextmanager
def running_server(app: FastAPI, timeout_s: float = 15.0) -> Iterator[str]:
    """Serve the app on an ephemeral port in a daemon thread. Yields the base URL."""
    import uvicorn

    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True, name="inquest-test-server")
    thread.start()
    deadline = time.time() + timeout_s
    while not server.started:
        if server.should_exit or time.time() > deadline:
            raise RuntimeError("test server did not start")
        time.sleep(0.05)
    sockets = list(server.servers[0].sockets) if server.servers else []
    if not sockets:
        raise RuntimeError("test server has no bound sockets")
    port = sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=timeout_s)


def _es_reachable(host: str) -> bool:
    from elasticsearch import AsyncElasticsearch

    async def _ping() -> bool:
        client = AsyncElasticsearch(host, request_timeout=5)
        try:
            await client.info()
            return True
        except Exception:
            return False
        finally:
            await client.close()

    return asyncio.run(_ping())


def _pg_reachable(dsn: str) -> bool:
    from sqlalchemy.ext.asyncio import create_async_engine

    async def _connect() -> bool:
        engine = create_async_engine(dsn, connect_args={"timeout": 5})
        try:
            async with engine.connect():
                return True
        except Exception:
            return False
        finally:
            await engine.dispose()

    return asyncio.run(_connect())


@pytest.fixture()
def es_index() -> Iterator[tuple[str, str]]:
    """Scratch ES index seeded with tenant-scoped docs. Deleted afterwards."""
    import pytest as _pytest

    if not _es_reachable(ES_HOST):
        _pytest.skip("elasticsearch staging is unreachable")
    from elasticsearch import AsyncElasticsearch

    base = f"inquest-it-{uuid.uuid4().hex[:8]}"
    concrete = f"logs-t-{base}"

    async def _setup() -> None:
        client = AsyncElasticsearch(ES_HOST, request_timeout=10)
        try:
            await client.indices.delete(index=concrete, ignore_unavailable=True)
            await client.index(
                index=concrete,
                document={
                    "message": "checkout failed for offer 28000",
                    "tenant_id": TENANT,
                    "@timestamp": "2026-01-01T00:00:00Z",
                },
                refresh=True,
            )
            await client.index(
                index=concrete,
                document={
                    "message": "payment ok",
                    "tenant_id": TENANT,
                    "@timestamp": "2026-01-02T00:00:00Z",
                },
                refresh=True,
            )
            await client.index(
                index=concrete,
                document={
                    "message": "checkout failed for offer 28000",
                    "tenant_id": "other",
                    "@timestamp": "2026-01-03T00:00:00Z",
                },
                refresh=True,
            )
        finally:
            await client.close()

    async def _teardown() -> None:
        client = AsyncElasticsearch(ES_HOST, request_timeout=10)
        try:
            await client.indices.delete(index=concrete, ignore_unavailable=True)
        finally:
            await client.close()

    asyncio.run(_setup())
    try:
        yield ES_HOST, base
    finally:
        asyncio.run(_teardown())


@pytest.fixture()
def pg_dsn() -> str:
    """Live staging Postgres DSN. Read-only except `inquest_it_*` scratch tables."""
    import pytest as _pytest

    if not _pg_reachable(PG_DSN):
        _pytest.skip("staging postgres is unreachable")
    return PG_DSN


@pytest.fixture()
def shopboot_stack():  # type: ignore[no-untyped-def]    """Boot isolated PG + ES + Spring Boot app; tear all down afterwards."""
    import shutil
    import socket
    import subprocess

    import httpx

    if shutil.which("docker") is None:
        pytest.skip("docker is absent")

    shopboot_dir = Path(__file__).resolve().parents[1] / "fixtures" / "c06" / "shopboot"
    suffix = uuid.uuid4().hex[:8]
    net = f"inquest-shopboot-{suffix}"
    pg, es, app = f"{net}-pg", f"{net}-es", f"{net}-app"

    def _run(*args: str) -> str:
        completed = subprocess.run(("docker", *args), capture_output=True, text=True, timeout=900)
        if completed.returncode != 0:
            raise RuntimeError(f"docker {' '.join(args)} failed: {completed.stderr.strip()}")
        return completed.stdout.strip()

    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    pg_port, es_port, app_port = _free_port(), _free_port(), _free_port()
    _run("network", "create", net)
    try:
        _run("build", "-t", "inquest-shopboot-it", str(shopboot_dir))
        _run(
            "run",
            "-d",
            "--name",
            pg,
            "--network",
            net,
            "-p",
            f"127.0.0.1:{pg_port}:5432",
            "-e",
            "POSTGRES_USER=shop",
            "-e",
            "POSTGRES_PASSWORD=shop",
            "-e",
            "POSTGRES_DB=shop",
            "-v",
            f"{shopboot_dir / 'db' / 'shop.sql'}:/docker-entrypoint-initdb.d/shop.sql:ro",
            "postgres:16",
        )
        _run(
            "run",
            "-d",
            "--name",
            es,
            "--network",
            net,
            "-p",
            f"127.0.0.1:{es_port}:9200",
            "-e",
            "discovery.type=single-node",
            "-e",
            "xpack.security.enabled=false",
            "docker.elastic.co/elasticsearch/elasticsearch:8.12.1",
        )
        _run(
            "run",
            "-d",
            "--name",
            app,
            "--network",
            net,
            "-p",
            f"127.0.0.1:{app_port}:8080",
            "-e",
            f"SPRING_DATASOURCE_URL=jdbc:postgresql://{pg}:5432/shop",
            "-e",
            "SPRING_DATASOURCE_USERNAME=shop",
            "-e",
            "SPRING_DATASOURCE_PASSWORD=shop",
            "-e",
            f"ES_URL=http://{es}:9200",
            "-e",
            "ES_INDEX=logs-t-shopboot",
            "inquest-shopboot-it",
        )
        es_base = f"http://127.0.0.1:{es_port}"
        deadline = time.time() + 120.0
        while time.time() < deadline:
            try:
                if httpx.get(es_base, timeout=5.0).status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(2.0)
        else:
            raise RuntimeError("shopboot ES never healthy")
        app_base = f"http://127.0.0.1:{app_port}"
        deadline = time.time() + 120.0
        while time.time() < deadline:
            try:
                if httpx.get(f"{app_base}/orders", timeout=5.0).status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(2.0)
        else:
            raise RuntimeError("shopboot app never healthy")
        yield {
            "pg_dsn": f"postgresql+asyncpg://shop:shop@127.0.0.1:{pg_port}/shop",
            "es_url": f"http://127.0.0.1:{es_port}",
            "app_base": app_base,
            "checkout_dir": shopboot_dir,
            "es_index_base": "shopboot",
            "network": net,
            "pg_alias": pg,
        }
    finally:
        for name in (app, pg, es):
            subprocess.run(("docker", "rm", "-f", name), capture_output=True, timeout=120)
        subprocess.run(("docker", "network", "rm", net), capture_output=True, timeout=120)


@pytest.fixture()
def snapshot_pool():  # type: ignore[no-untyped-def]    """Ephemeral sqlite investigations store for catalog snapshots."""
    from inquest.foundation.persistence import DatabaseName, EnginePool
    from inquest.foundation.persistence.core.base import InvestigationsBase

    pool = EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )

    async def _create() -> None:
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)

    asyncio.run(_create())
    yield pool
    asyncio.run(pool.dispose())


def make_app(  # type: ignore[no-untyped-def]
    grants=None,
    log_search=None,
    catalog=None,
    evidence=None,
    evidence_rows=None,
    checkout_root=SHOP_REPO,
):
    """Build the edge app with real code search and swappable live adapters."""

    from inquest.code_intel.search import CodeSearchService
    from inquest.edge.app import EdgeServices, create_app
    from inquest.edge.enforcement import SessionState
    from inquest.edge.operator_deps import OperatorServices
    from inquest.evidence.gateway import InMemoryEvidenceGateway
    from inquest.runtime.db import InMemoryCatalogStore
    from inquest.runtime.logs import InMemoryLogSearchService
    from inquest.runtime.services import build_database_catalog_service
    from tests.doubles import AllowAllGrants
    from tests.doubles.operator_ports import (
        FakeApplications,
        FakeCandidates,
        FakeCredentials,
        FakeDatasourceCatalog,
        FakeMemberships,
        FakeOperators,
        FakeOperatorSecrets,
        FakeRegistry,
        FakeTenants,
        FakeUsers,
    )

    grants = grants or AllowAllGrants()
    operator_services = OperatorServices(
        operators=FakeOperators(),
        tenants=FakeTenants(),
        users=FakeUsers(),
        memberships=FakeMemberships(),
        operator_secrets=FakeOperatorSecrets(),
        applications=FakeApplications(),
        candidates=FakeCandidates(),
        datasources=FakeDatasourceCatalog(),
        credentials=FakeCredentials(),
        registry=FakeRegistry(),
    )
    app: FastAPI = create_app(
        EdgeServices(
            code_search=CodeSearchService(),
            log_search=log_search or InMemoryLogSearchService(),
            catalog=catalog or build_database_catalog_service(grants, InMemoryCatalogStore()),
            evidence=evidence or InMemoryEvidenceGateway(grants, rows=tuple(evidence_rows or ())),
            checkout_root=checkout_root,
        ),
        operator_services=operator_services,
        enforce_auth=False,
        test_session=SessionState(user_id="integration-test", tenant_id="t", is_root=True),
    )
    return app
