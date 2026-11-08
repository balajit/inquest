"""C12 operator routes: users, memberships, and grants contracts over fakes."""

from __future__ import annotations

from operator_harness import (
    _client,
    _mkuser,
    _operator,
    _seeded,
)

from inquest.operator.model import Operator, Tenant


def test_user_create_carries_first_membership() -> None:
    """Creation implies first membership: user plus grant in one call."""
    client = _seeded()
    created = client.post(
        "/v1/operator/op-1/users",
        json={
            "user_id": "u-1",
            "tenant_id": "Apple-billing",
            "granted_by": "op-1",
            "reason": "first hire",
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["user"]["user_id"] == "u-1"
    assert body["user"]["operator_id"] == "op-1"
    assert len(body["memberships"]) == 1
    assert body["memberships"][0]["tenant_id"] == "Apple-billing"
    fetched = client.get("/v1/operator/users/u-1")
    assert fetched.status_code == 200
    assert fetched.json()["operator_id"] == "op-1"


def test_user_create_rejects_foreign_tenant() -> None:
    """Users cannot point their first membership at another operator's tenant."""
    operator = _operator()
    operator.operators.rows["op-2"] = Operator(id="op-2", tenant_prefix="Beta-")
    operator.tenants.rows["Beta-billing"] = Tenant(
        tenant_id="Beta-billing", operator_id="op-2", display_name="Billing"
    )
    client = _client(operator)
    response = client.post(
        "/v1/operator/op-1/users",
        json={
            "user_id": "u-x",
            "tenant_id": "Beta-billing",
            "granted_by": "op-1",
            "reason": "poach",
        },
    )
    assert response.status_code == 400


def test_user_create_unknown_operator_or_tenant_404() -> None:
    """Foreign operators 403; unknown tenants fail with 404, never a bare user."""
    client = _seeded()
    ghost_op = client.post(
        "/v1/operator/op-ghost/users",
        json={
            "user_id": "u-x",
            "tenant_id": "Apple-billing",
            "granted_by": "op-ghost",
            "reason": "x",
        },
    )
    assert ghost_op.status_code == 403
    ghost_tenant = client.post(
        "/v1/operator/op-1/users",
        json={"user_id": "u-x", "tenant_id": "Apple-ghost", "granted_by": "op-1", "reason": "x"},
    )
    assert ghost_tenant.status_code == 404


def test_grant_requires_reason_and_known_rows() -> None:
    """Missing reason fails validation; unknown tenant/user fail with 404."""
    client = _seeded()
    _mkuser(client, "u-1")
    missing_reason = client.post(
        "/v1/operator/memberships",
        json={
            "tenant_id": "Apple-billing",
            "user_id": "u-1",
            "granted_by": "op-1",
            "reason": "",
        },
    )
    assert missing_reason.status_code == 400
    ghost_tenant = client.post(
        "/v1/operator/memberships",
        json={
            "tenant_id": "Apple-ghost",
            "user_id": "u-1",
            "granted_by": "op-1",
            "reason": "billing triage",
        },
    )
    assert ghost_tenant.status_code == 404
    ghost_user = client.post(
        "/v1/operator/memberships",
        json={
            "tenant_id": "Apple-billing",
            "user_id": "ghost",
            "granted_by": "op-1",
            "reason": "billing triage",
        },
    )
    assert ghost_user.status_code == 404


def test_grant_enforces_granter_scope() -> None:
    """Non-admin members and cross-tenant admins cannot grant; root can."""
    client = _seeded()
    _mkuser(client, "member-1")
    _mkuser(client, "admin-1", is_admin="admin")
    member_grant = client.post(
        "/v1/operator/memberships",
        json={
            "tenant_id": "Apple-billing",
            "user_id": "member-1",
            "granted_by": "member-1",
            "reason": "self promote",
            "is_admin": "admin",
        },
    )
    assert member_grant.status_code == 403
    client.post("/v1/operator/op-1/tenants", json={"entered": "ledger"})
    cross = client.post(
        "/v1/operator/memberships",
        json={
            "tenant_id": "Apple-ledger",
            "user_id": "member-1",
            "granted_by": "admin-1",
            "reason": "other tenant",
        },
    )
    assert cross.status_code == 403
    admin_grant = client.post(
        "/v1/operator/memberships",
        json={
            "tenant_id": "Apple-billing",
            "user_id": "member-1",
            "granted_by": "admin-1",
            "reason": "same tenant",
            "is_admin": "admin",
        },
    )
    assert admin_grant.status_code == 201, admin_grant.text


def test_grant_list_resolve_revoke_flow() -> None:
    """Grant, list by user, resolve explicit and default sessions, revoke."""
    client = _seeded()
    _mkuser(client, "u-1")
    granted = client.post(
        "/v1/operator/memberships",
        json={
            "tenant_id": "Apple-billing",
            "user_id": "u-1",
            "granted_by": "op-1",
            "reason": "billing triage",
            "is_default": True,
        },
    )
    assert granted.status_code == 201, granted.text
    listed = client.get("/v1/operator/memberships", params={"user_id": "u-1"})
    assert listed.status_code == 200
    assert len(listed.json()) == 2
    explicit = client.post(
        "/v1/operator/session/resolve",
        json={"user_id": "u-1", "tenant_id": "Apple-billing"},
    )
    assert explicit.status_code == 200
    assert explicit.json()["is_default_tenant"] is True
    defaulted = client.post("/v1/operator/session/resolve", json={"user_id": "u-1"})
    assert defaulted.status_code == 200
    assert defaulted.json()["tenant_id"] == "Apple-billing"
    revoked = client.post(
        "/v1/operator/memberships/revoke",
        json={"tenant_id": "Apple-billing", "user_id": "u-1", "revoked_by": "op-1"},
    )
    assert revoked.status_code == 200
    assert revoked.json() == {"revoked": True}
    revoked_again = client.post(
        "/v1/operator/memberships/revoke",
        json={"tenant_id": "Apple-billing", "user_id": "u-1", "revoked_by": "op-1"},
    )
    assert revoked_again.json() == {"revoked": True}
    after = client.post(
        "/v1/operator/session/resolve",
        json={"user_id": "u-1", "tenant_id": "Apple-billing"},
    )
    assert after.status_code == 403


def test_revoke_enforces_revoker_scope() -> None:
    """Non-admin members cannot revoke; tenant admins can."""
    client = _seeded()
    _mkuser(client, "member-1")
    _mkuser(client, "admin-1", is_admin="admin")
    refused = client.post(
        "/v1/operator/memberships/revoke",
        json={"tenant_id": "Apple-billing", "user_id": "member-1", "revoked_by": "member-1"},
    )
    assert refused.status_code == 403
    allowed = client.post(
        "/v1/operator/memberships/revoke",
        json={"tenant_id": "Apple-billing", "user_id": "member-1", "revoked_by": "admin-1"},
    )
    assert allowed.status_code == 200
    assert allowed.json() == {"revoked": True}


def test_user_create_rejects_operator_id() -> None:
    """A user id equal to the operator id fails closed: it would inherit root grants."""
    client = _seeded()
    response = client.post(
        "/v1/operator/op-1/users",
        json={
            "user_id": "op-1",
            "tenant_id": "Apple-billing",
            "granted_by": "op-1",
            "reason": "squat",
        },
    )
    assert response.status_code == 400
    assert "operator id" in response.json()["error"]
