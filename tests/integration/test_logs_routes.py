"""Integration: log search against the live staging Elasticsearch."""

import httpx
import pytest

from inquest.runtime.elastic import build_caller
from inquest.runtime.services import build_elastic_log_search_service
from tests.integration.conftest import ES_HOST, TENANT, make_app, running_server


@pytest.fixture()
def live_log_service(es_index):  # type: ignore[no-untyped-def]
    from elasticsearch import AsyncElasticsearch

    from inquest.runtime import RuntimeConfig

    client = AsyncElasticsearch(ES_HOST, request_timeout=10)
    return build_elastic_log_search_service(RuntimeConfig(), build_caller(client, 5.0))


def test_logs_search_live_index(es_index, live_log_service) -> None:  # type: ignore[no-untyped-def]
    """Seeded docs are found by content; other tenants' docs are invisible."""
    _, base = es_index
    app = make_app(log_search=live_log_service)
    with running_server(app) as url:
        response = httpx.post(
            f"{url}/v1/logs/search",
            json={"tenant_id": TENANT, "index": base, "query": "checkout"},
            timeout=30.0,
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1
    assert "offer 28000" in body["hits"][0]["message"]


def test_logs_search_tenant_isolation(es_index, live_log_service) -> None:  # type: ignore[no-untyped-def]
    """An empty query for another tenant sees nothing, not an error."""
    _, base = es_index
    app = make_app(log_search=live_log_service)
    with running_server(app) as url:
        response = httpx.post(
            f"{url}/v1/logs/search",
            json={"tenant_id": "nobody", "index": base, "query": ""},
            timeout=30.0,
        )
    assert response.status_code == 200
    assert response.json()["total"] == 0


def test_logs_search_missing_index_is_empty(es_index, live_log_service) -> None:  # type: ignore[no-untyped-def]
    """Unknown indices are absence, not failure."""
    _, _base = es_index
    app = make_app(log_search=live_log_service)
    with running_server(app) as url:
        response = httpx.post(
            f"{url}/v1/logs/search",
            json={"tenant_id": TENANT, "index": "inquest-it-nope-zzz", "query": ""},
            timeout=30.0,
        )
    assert response.status_code == 200
    assert response.json()["total"] == 0


def test_logs_bad_body_is_rejected() -> None:
    """Malformed payloads fail closed before any adapter runs."""
    from inquest.runtime.logs import InMemoryLogSearchService

    app = make_app(log_search=InMemoryLogSearchService())
    with running_server(app) as url:
        response = httpx.post(f"{url}/v1/logs/search", json={"tenant_id": "t"}, timeout=30.0)
    assert response.status_code == 400
