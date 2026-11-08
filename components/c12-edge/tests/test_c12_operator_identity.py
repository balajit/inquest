"""C12 operator routes: operator identity, sessions, and directory contracts over fakes."""

from __future__ import annotations

from fastapi.testclient import TestClient
from operator_harness import (
    _TEST_SECRET,
    _client,
    _empty,
    _mkuser,
    _operator,
    _operator_session,
    _seeded,
    _signup_payload,
)

from inquest.edge.enforcement import SESSION_COOKIE
from inquest.operator.auth import mint_session


def test_operator_ensure_captures_prefix() -> None:
    """POST ensures the operator and returns the captured prefix."""
    client = _client(_operator())
    created = client.post(
        "/v1/operator",
        json={"id": "op-9", "display_name": "Nine", "tenant_prefix": "Nine-"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["tenant_prefix"] == "Nine-"
    foreign = client.get("/v1/operator/op-9")
    assert foreign.status_code == 403
    assert foreign.json()["kind"] == "operator-mismatch"


def test_operator_get_foreign_is_403() -> None:
    """Cross-operator reads fail closed, never with an empty row."""
    client = _client(_operator())
    response = client.get("/v1/operator/op-ghost")
    assert response.status_code == 403
    assert response.json()["kind"] == "operator-mismatch"


def test_operator_detail_returns_hierarchy() -> None:
    """One bootstrap call returns tenants plus users with role-tenant pairs."""
    client = _seeded()
    _mkuser(client, "admin-1", is_admin="admin")
    detail = client.get("/v1/operator/op-1")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["operator"]["tenant_prefix"] == "Apple-"
    assert [tenant["tenant_id"] for tenant in body["tenants"]] == ["Apple-billing"]
    users = {row["user"]["user_id"]: row for row in body["users"]}
    assert set(users) == {"admin-1"}
    assert users["admin-1"]["memberships"][0]["tenant_id"] == "Apple-billing"


def test_session_without_membership_is_403() -> None:
    """No live row means no session; the reason names the gap."""
    client = _seeded()
    client.post(
        "/v1/operator/op-1/users",
        json={
            "user_id": "u-9",
            "tenant_id": "Apple-billing",
            "granted_by": "op-1",
            "reason": "seed",
        },
    )
    client.post(
        "/v1/operator/memberships/revoke",
        json={"tenant_id": "Apple-billing", "user_id": "u-9", "revoked_by": "op-1"},
    )
    response = client.post(
        "/v1/operator/session/resolve",
        json={"user_id": "u-9", "tenant_id": "Apple-billing"},
    )
    assert response.status_code == 403


def test_list_requires_filter() -> None:
    """Unfiltered membership listing fails validation with 400."""
    client = _client(_operator())
    response = client.get("/v1/operator/memberships")
    assert response.status_code == 400


def test_operator_missing_is_503() -> None:
    """Variants without operator wiring fail closed, never with empty rows."""
    client = _client()
    response = client.post("/v1/operator/op-1/tenants", json={"entered": "x"})
    assert response.status_code == 503
    missing = client.post("/v1/operator", json={"id": "op-1", "tenant_prefix": "P-"})
    assert missing.status_code == 503


def test_status_lists_operator_directory() -> None:
    """Landing discovery names every operator; SSO off with no config."""
    client = _client(_operator())
    body = client.get("/bff/status").json()
    assert body["operator_exists"] is True
    assert body["sso_enabled"] is False
    assert body["operators"] == [{"id": "op-1", "display_name": ""}]


def test_root_signin_lands_on_console_despite_tenants() -> None:
    """Root signin always mints operator scope; tenants are entered explicitly."""
    client = _client(_empty())
    created = client.post("/bff/signup", json=_signup_payload())
    assert created.status_code == 201, created.text
    tenant = client.post("/v1/operator/op-1/tenants", json={"entered": "billing"})
    assert tenant.status_code == 201, tenant.text
    signed = client.post("/bff/signin", json={"user_id": "op-1", "password": "correct-horse-12"})
    assert signed.status_code == 200, signed.text
    assert signed.json()["scope"] == "operator"
    assert signed.json()["tenant_id"] is None
    assert signed.json()["is_root"] is True


def test_root_steps_out_of_tenant_back_to_console() -> None:
    """POST /bff/session/operator restores operator scope for roots only."""
    client = _operator_session(_client(_operator()))
    switched = client.post("/bff/session/tenant", json={"tenant_id": "Apple-billing"})
    assert switched.status_code == 200, switched.text
    assert switched.json()["scope"] == "tenant"
    restored = client.post("/bff/session/operator")
    assert restored.status_code == 200, restored.text
    assert restored.json()["scope"] == "operator"
    assert restored.json()["tenant_id"] is None


def test_session_operator_rejects_non_root() -> None:
    """A tenant member cannot step up into operator scope."""
    client = _seeded()
    _mkuser(client, "u-1", granter="op-1", is_admin="member")
    member = TestClient(
        client.app,
        cookies={
            SESSION_COOKIE: mint_session("u-1", "Apple-billing", "local", _TEST_SECRET, 3600, False)
        },
    )
    response = member.post("/bff/session/operator")
    assert response.status_code == 403
    assert response.json()["kind"] == "operator-mismatch"


def test_operator_session_reports_scope() -> None:
    """Operator sessions carry null tenant plus operator scope."""
    client = _operator_session(_client(_operator()))
    body = client.get("/bff/session").json()
    assert body["scope"] == "operator"
    assert body["tenant_id"] is None
    assert body["is_admin"] is True


def test_operator_session_rejected_on_data_plane() -> None:
    """Gateway calls fail closed without a tenant, never with a partial scope."""
    client = _operator_session(_client(_operator()))
    response = client.post("/v1/code/search", json={"tenant_id": "Apple-billing", "query": "x"})
    assert response.status_code == 403
    assert response.json()["kind"] == "tenant-mismatch"


def test_operator_session_creates_tenant_then_scopes_down() -> None:
    """Tenantless root creates a tenant on operator scope, then scopes into it."""
    client = _operator_session(_client(_operator()))
    created = client.post("/v1/operator/op-1/tenants", json={"entered": "ledger"})
    assert created.status_code == 201, created.text
    assert created.json()["tenant_id"] == "Apple-ledger"
    switched = client.post("/bff/session/tenant", json={"tenant_id": "Apple-ledger"})
    assert switched.status_code == 200, switched.text
    body = switched.json()
    assert body["scope"] == "tenant"
    assert body["tenant_id"] == "Apple-ledger"
