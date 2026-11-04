"""Integration: code search over the real fixture checkout through HTTP."""

import httpx

from tests.integration.conftest import SHOP_REPO, make_app, running_server


def test_code_search_fixture_repo() -> None:
    """Real C05 parsing + search over the fixture tree, served live."""

    assert SHOP_REPO.is_dir()
    with running_server(make_app()) as base:
        response = httpx.post(
            f"{base}/v1/code/search",
            json={"tenant_id": "t", "query": "checkout quantity", "limit": 10},
            timeout=30.0,
        )
    assert response.status_code == 200, response.text
    hits = response.json()["hits"]
    assert len(hits) >= 1
    assert all(hit["path"].startswith("shop/") for hit in hits)


def test_code_search_empty_query_matches_nothing() -> None:
    """An empty query tokenizes to nothing and matches nothing — not an error."""
    with running_server(make_app()) as base:
        response = httpx.post(
            f"{base}/v1/code/search", json={"tenant_id": "t", "query": ""}, timeout=30.0
        )
    assert response.status_code == 200
    assert response.json()["hits"] == []


def test_code_search_rejects_bad_body() -> None:
    """Validation failures are typed, never tracebacks."""
    with running_server(make_app()) as base:
        response = httpx.post(f"{base}/v1/code/search", json={"query": "x"}, timeout=30.0)
    assert response.status_code == 400
    assert response.json()["kind"] == "invalid_request"
