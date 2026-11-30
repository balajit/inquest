"""Integration: failure paths prove every module fails closed with typed errors."""

import httpx

from inquest.runtime.elastic import build_caller
from inquest.runtime.services import build_elastic_log_search_service
from tests.integration.conftest import TENANT, make_app, running_server


def _es_down_app():  # type: ignore[no-untyped-def]
    from elasticsearch import AsyncElasticsearch

    from inquest.runtime import RuntimeConfig

    client = AsyncElasticsearch("http://127.0.0.1:1", request_timeout=2)
    return make_app(
        log_search=build_elastic_log_search_service(RuntimeConfig(), build_caller(client, 1.0))
    )


def test_logs_backend_down_is_502() -> None:
    """An unreachable cluster maps to typed unavailability, not a traceback."""
    with running_server(_es_down_app()) as base:
        response = httpx.post(
            f"{base}/v1/logs/search",
            json={"tenant_id": TENANT, "index": "app", "query": ""},
            timeout=30.0,
        )
    assert response.status_code == 502
    assert response.json()["kind"] == "unavailable"


def test_malformed_json_is_rejected() -> None:
    """Unparseable bodies fail closed with kind, never a 500."""
    with running_server(make_app()) as base:
        response = httpx.post(
            f"{base}/v1/evidence/retrieve",
            content=b"{not json",
            headers={"Content-Type": "application/json"},
            timeout=30.0,
        )
    assert response.status_code in (400, 422)
    assert response.json()["kind"] == "invalid_request"


def test_unknown_route_is_404() -> None:
    """No silent catch-alls: unknown paths stay 404."""
    with running_server(make_app()) as base:
        response = httpx.get(f"{base}/v1/nope", timeout=30.0)
    assert response.status_code == 404


def test_grant_refusal_stays_a_miss_not_an_error() -> None:
    """Denied reads surface as typed misses inside a 200, never as failures."""
    from inquest.evidence.gateway import InMemoryEvidenceGateway
    from inquest.evidence.model import EvidenceRow, EvidenceSource
    from tests.doubles import DenyAllGrants

    gateway = InMemoryEvidenceGateway(DenyAllGrants())
    gateway.preload(
        EvidenceRow(
            tenant_id=TENANT,
            source=EvidenceSource.LOG,
            datasource_id="logs",
            ref="logs-t-app",
            snippet="x",
            score=1.0,
        )
    )
    with running_server(make_app(evidence=gateway)) as base:
        response = httpx.post(
            f"{base}/v1/evidence/retrieve", json={"tenant_id": TENANT}, timeout=30.0
        )
    assert response.status_code == 200
    body = response.json()
    assert body["entries"] == []
    log_misses = [m for m in body["misses"] if m["source"] == "log"]
    assert len(log_misses) == 1
    assert log_misses[0]["reason"] == "ungranted"
    assert log_misses[0]["grant_reason"] == "no_match"
    assert {m["source"] for m in body["misses"]} == {
        "code",
        "table",
        "catalog",
        "log",
        "row",
        "config",
    }
