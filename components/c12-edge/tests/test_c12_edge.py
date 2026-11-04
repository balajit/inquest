"""C12 edge tests: offline route contracts with fake services, no network."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
from pydantic import SecretStr

from inquest.code_intel.model import TableRef, TableSchema
from inquest.code_intel.search import CodeSearchPort, CodeSearchService
from inquest.edge.app import create_app
from inquest.edge.deps import EdgeServices
from inquest.evidence.gateway import EvidenceGatewayPort, InMemoryEvidenceGateway
from inquest.evidence.model import EvidenceRow, EvidenceSource
from inquest.foundation.resiliency import AuthFailedError, FailureKind, ResiliencyError
from inquest.runtime.db import (
    DatabaseCatalogPort,
    DatabaseCatalogRequest,
    DatabaseCatalogResult,
    DatabaseDialect,
    DatasourceRef,
    DatasourceRefusedError,
    InMemoryCatalogStore,
)
from inquest.runtime.logs import InMemoryLogSearchService, LogHit, LogSearchPort
from inquest.runtime.services import build_database_catalog_service
from tests.doubles import AllowAllGrants, DenyAllGrants, ScriptedCatalog

_FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "c05"
_SHOP = _FIXTURES / "sample-python"


def _services(
    code_search: CodeSearchPort | None = None,
    log_search: LogSearchPort | None = None,
    catalog: DatabaseCatalogPort | None = None,
    evidence: EvidenceGatewayPort | None = None,
    checkout_root: Path | None = None,
) -> EdgeServices:
    """Default wiring with fakes; override any leg per test."""
    return EdgeServices(
        code_search=code_search or CodeSearchService(),
        log_search=log_search or InMemoryLogSearchService(),
        catalog=catalog or build_database_catalog_service(AllowAllGrants(), InMemoryCatalogStore()),
        evidence=evidence or InMemoryEvidenceGateway(AllowAllGrants()),
        checkout_root=checkout_root or _SHOP,
    )


def _client(services: EdgeServices | None = None) -> TestClient:
    return TestClient(create_app(services or _services()), raise_server_exceptions=False)


def _orders_table() -> TableSchema:
    return TableSchema(
        table_ref=TableRef(datasource_id="shop", table_name="orders"),
        columns=(),
        primary_key=("id",),
        foreign_keys=(),
    )


def test_healthz_ok() -> None:
    """Liveness probe answers without touching any service."""
    response = _client().get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_code_search_over_fixture_checkout() -> None:
    """Real C05 services run over the fixture tree through HTTP."""
    response = _client().post(
        "/v1/code/search", json={"tenant_id": "t", "query": "checkout", "limit": 10}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["hits"]) >= 1
    assert all(hit["path"].startswith("shop/") for hit in body["hits"])


def test_code_search_rejects_bad_body() -> None:
    """Missing tenant fails validation with kind, not a traceback."""
    response = _client().post("/v1/code/search", json={"query": "x"})
    assert response.status_code == 400
    assert response.json()["kind"] == "invalid_request"


def test_logs_search_round_trip() -> None:
    """Preloaded rows come back ranked through the route."""
    log_search = InMemoryLogSearchService()
    log_search.preload(
        LogHit(
            id="1",
            index="app",
            timestamp=datetime(2026, 1, 1, tzinfo=UTC),
            message="checkout failed for offer 28000",
            tenant_id="t",
            fields={},
        )
    )
    response = _client(_services(log_search=log_search)).post(
        "/v1/logs/search", json={"tenant_id": "t", "index": "app", "query": "offer"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 1


def test_catalog_capture_round_trip() -> None:
    """Scripted snapshot serves through the route with dialect intact."""
    catalog = ScriptedCatalog(_orders_table())
    response = _client(_services(catalog=catalog)).post(
        "/v1/catalog/capture",
        json={
            "tenant_id": "t",
            "source": {
                "datasource_id": "shop",
                "dialect": "postgresql",
                "dsn": "postgresql+asyncpg://u:p@localhost/db",
            },
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [t["table_ref"]["table_name"] for t in body["tables"]] == ["orders"]
    assert body["dialect"] == "postgresql"
    assert body["from_snapshot"] is True


def test_catalog_capture_rejects_bad_body() -> None:
    """Missing source fails validation before any port is touched."""
    response = _client().post("/v1/catalog/capture", json={"tenant_id": "t"})
    assert response.status_code == 400
    assert response.json()["kind"] == "invalid_request"


def test_catalog_capture_refused_maps_to_403() -> None:
    """Grant refusal surfaces as forbidden with the table named."""

    class _RefusingCatalog:
        async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
            _ = request
            raise DatasourceRefusedError("orders", "no_match")

    assert isinstance(_RefusingCatalog(), DatabaseCatalogPort)
    response = _client(_services(catalog=_RefusingCatalog())).post(  # type: ignore[arg-type]
        "/v1/catalog/capture",
        json={
            "tenant_id": "t",
            "source": {
                "datasource_id": "shop",
                "dialect": "postgresql",
                "dsn": "postgresql+asyncpg://u:p@localhost/db",
            },
        },
    )
    assert response.status_code == 403
    assert response.json()["table"] == "orders"
    assert "no_match" in response.json()["reason"]


def test_logs_auth_failure_maps_to_502() -> None:
    """Provider auth failures cross the wire as typed 502s."""

    class _RefusingLogs:
        async def search(self, request: object) -> object:
            raise AuthFailedError("bad credentials")

    assert isinstance(_RefusingLogs(), LogSearchPort)
    response = _client(_services(log_search=_RefusingLogs())).post(  # type: ignore[arg-type]
        "/v1/logs/search", json={"tenant_id": "t", "index": "app"}
    )
    assert response.status_code == 502
    assert response.json()["kind"] == "auth_failed"


def test_logs_timeout_maps_to_504() -> None:
    """Provider timeouts cross the wire as typed 504s."""

    class _SlowLogs:
        async def search(self, request: object) -> object:
            raise ResiliencyError(FailureKind.TIMEOUT, "slow cluster")

    assert isinstance(_SlowLogs(), LogSearchPort)
    response = _client(_services(log_search=_SlowLogs())).post(  # type: ignore[arg-type]
        "/v1/logs/search", json={"tenant_id": "t", "index": "app"}
    )
    assert response.status_code == 504
    assert response.json()["kind"] == "timeout"


def test_unexpected_failure_maps_to_500_without_payload() -> None:
    """Unknown faults surface exc_type only, never internals."""

    class _BrokenEvidence:
        async def retrieve(self, request: object) -> object:
            raise RuntimeError("s3cr3t backend exploded")

    from inquest.evidence.model import EvidenceGatewayPort as _Port

    assert isinstance(_BrokenEvidence(), _Port)
    response = _client(_services(evidence=_BrokenEvidence())).post(  # type: ignore[arg-type]
        "/v1/evidence/retrieve", json={"tenant_id": "t"}
    )
    assert response.status_code == 500
    body = response.json()
    assert body["exc_type"] == "RuntimeError"
    assert "s3cr3t" not in response.text


def test_evidence_retrieve_round_trip_and_grant_refusal() -> None:
    """Preloaded rows filter by tenant; denials become misses, not errors."""
    evidence = InMemoryEvidenceGateway(AllowAllGrants())
    evidence.preload(
        EvidenceRow(
            tenant_id="t",
            source=EvidenceSource.CODE,
            datasource_id="shop",
            ref="shop/service.py",
            snippet="checkout",
            score=2.0,
        )
    )
    allowed = _client(_services(evidence=evidence)).post(
        "/v1/evidence/retrieve", json={"tenant_id": "t", "query": "checkout"}
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["total"] == 1
    assert allowed.json()["entries"][0]["ref"] == "shop/service.py"

    denied = InMemoryEvidenceGateway(DenyAllGrants())
    denied.preload(
        EvidenceRow(
            tenant_id="t",
            source=EvidenceSource.CODE,
            datasource_id="shop",
            ref="shop/service.py",
            snippet="checkout",
            score=2.0,
        )
    )
    refused = _client(_services(evidence=denied)).post(
        "/v1/evidence/retrieve", json={"tenant_id": "t"}
    )
    assert refused.status_code == 200
    assert refused.json()["total"] == 0
    assert refused.json()["misses"][0]["reason"].startswith("ungranted:")


def test_evidence_rejects_bad_body() -> None:
    """Missing tenant fails validation before any port is touched."""
    response = _client().post("/v1/evidence/retrieve", json={"query": "x"})
    assert response.status_code == 400


def test_datasource_ref_secret_stays_secret() -> None:
    """DSN strings validate as secrets and never echo in responses."""
    ref = DatasourceRef(
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        dsn=SecretStr("postgresql+asyncpg://u:p@localhost/db"),
    )
    assert ref.dsn.get_secret_value().startswith("postgresql+asyncpg://")
    assert "u:p@localhost" not in ref.model_dump_json()


def test_interface_surface() -> None:
    """Contract module re-exports the edge vocabulary."""
    from inquest.edge import (
        EdgeServices as _Services,
    )
    from inquest.edge import (
        create_app as _create_app,
    )
    from inquest.edge import (
        router as _router,
    )

    assert _Services is EdgeServices
    assert callable(_create_app)
    assert any(route.path == "/v1/code/search" for route in _router.routes)
