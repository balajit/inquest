"""Integration: catalog capture against the live staging Postgres (read-only)."""

import httpx

from inquest.runtime.persistence.stores import DbCatalogStore
from inquest.runtime.services import build_database_catalog_service
from tests.doubles import AllowAllGrants, DenyAllGrants
from tests.integration.conftest import TENANT, make_app, running_server


def _live_service(grants, snapshot_pool):  # type: ignore[no-untyped-def]
    return build_database_catalog_service(grants, DbCatalogStore(snapshot_pool))


def _body(dsn: str, **overrides: object) -> dict:
    body: dict[str, object] = {
        "tenant_id": TENANT,
        "source": {
            "datasource_id": "iap-stage",
            "dialect": "postgresql",
            "dsn": dsn,
        },
    }
    body.update(overrides)
    return body


def test_catalog_capture_live_catalog(pg_dsn, snapshot_pool) -> None:  # type: ignore[no-untyped-def]
    """Reflection over the live catalog persists a snapshot and serves it back."""
    app = make_app(catalog=_live_service(AllowAllGrants(), snapshot_pool))
    with running_server(app) as url:
        response = httpx.post(f"{url}/v1/catalog/capture", json=_body(pg_dsn), timeout=60.0)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["dialect"] == "postgresql"
    assert len(body["tables"]) > 10
    assert body["from_snapshot"] is False


def test_catalog_ttl_reuse_serves_snapshot(pg_dsn, snapshot_pool) -> None:  # type: ignore[no-untyped-def]
    """A second capture within max_age hits the snapshot, not the cluster."""
    app = make_app(catalog=_live_service(AllowAllGrants(), snapshot_pool))
    payload = _body(pg_dsn, max_age_s=3600.0)
    with running_server(app) as url:
        first = httpx.post(f"{url}/v1/catalog/capture", json=payload, timeout=60.0)
        assert first.status_code == 200
        second = httpx.post(f"{url}/v1/catalog/capture", json=payload, timeout=60.0)
    assert second.status_code == 200
    assert second.json()["from_snapshot"] is True
    assert second.json()["tables"] == first.json()["tables"]


def test_catalog_grant_refusal_is_403(pg_dsn, snapshot_pool) -> None:  # type: ignore[no-untyped-def]
    """Denied capabilities fail closed with the table named, never a traceback."""
    app = make_app(catalog=_live_service(DenyAllGrants(), snapshot_pool))
    with running_server(app) as url:
        response = httpx.post(f"{url}/v1/catalog/capture", json=_body(pg_dsn), timeout=60.0)
    assert response.status_code == 403
    body = response.json()
    assert body["kind"] == "refused"
    assert body["table"]


def test_catalog_unreachable_host_is_502(snapshot_pool) -> None:  # type: ignore[no-untyped-def]
    """An unreachable database maps to typed unavailability, proving the path."""
    bad = "postgresql+asyncpg://u:p@127.0.0.1:1/db"
    app = make_app(catalog=_live_service(AllowAllGrants(), snapshot_pool))
    with running_server(app) as url:
        response = httpx.post(f"{url}/v1/catalog/capture", json=_body(bad), timeout=60.0)
    assert response.status_code == 502
    assert response.json()["kind"] == "unavailable"
