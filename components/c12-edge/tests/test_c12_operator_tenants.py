"""C12 operator routes: tenant and user profile rows contracts over fakes."""

from __future__ import annotations

from operator_harness import (
    _client,
    _mkuser,
    _operator,
    _seeded,
)

from inquest.operator.model import OperatorUser, Tenant


def test_tenant_create_and_get_round_trip() -> None:
    """POST under the operator composes prefix plus entered."""
    client = _client(_operator())
    created = client.post(
        "/v1/operator/op-1/tenants",
        json={"entered": "billing", "display_name": "Billing"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["tenant_id"] == "Apple-billing"
    assert created.json()["operator_id"] == "op-1"
    fetched = client.get("/v1/operator/tenants/Apple-billing")
    assert fetched.status_code == 200
    assert fetched.json()["display_name"] == "Billing"


def test_tenant_create_replay_returns_recorded() -> None:
    """Same operator plus entered replays the recorded row, never a duplicate."""
    client = _client(_operator())
    first = client.post("/v1/operator/op-1/tenants", json={"entered": "billing"})
    second = client.post("/v1/operator/op-1/tenants", json={"entered": "billing"})
    assert first.status_code == 201
    assert second.status_code == 201
    assert second.json()["tenant_id"] == "Apple-billing"


def test_tenant_create_requires_operator_context() -> None:
    """Foreign operators 403; prefix-less operators and blank prefixes 400."""
    client = _client(_operator(prefix=""))
    ghost = client.post("/v1/operator/op-ghost/tenants", json={"entered": "billing"})
    assert ghost.status_code == 403
    bare = client.post("/v1/operator/op-1/tenants", json={"entered": "billing"})
    assert bare.status_code == 400
    blank = client.post("/v1/operator", json={"id": "op-2", "tenant_prefix": ""})
    assert blank.status_code == 400


def test_tenant_get_unknown_is_404() -> None:
    """Unknown tenants fail with 404, never an empty row."""
    client = _client(_operator())
    response = client.get("/v1/operator/tenants/Apple-ghost")
    assert response.status_code == 404


def test_patch_tenant_profile() -> None:
    """Root updates tenant display name and contact; id and owner stay."""
    client = _client(_operator())
    response = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing",
        json={"display_name": "Billing EU", "contact": "billing@example.com"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["display_name"] == "Billing EU"
    assert body["contact"] == "billing@example.com"
    assert body["tenant_id"] == "Apple-billing"
    assert body["operator_id"] == "op-1"


def test_patch_tenant_unknown_is_404() -> None:
    """Unknown tenants fail with 404, never an empty row."""
    client = _client(_operator())
    response = client.patch("/v1/operator/op-1/tenants/Apple-ghost", json={"display_name": "Ghost"})
    assert response.status_code == 404


def test_patch_tenant_foreign_operator_is_403() -> None:
    """Roots never touch another operator's tenants."""
    client = _client(_operator())
    response = client.patch(
        "/v1/operator/op-ghost/tenants/Apple-billing",
        json={"display_name": "Taken"},
    )
    assert response.status_code == 403


def test_patch_tenant_foreign_rows_are_404() -> None:
    """Another operator's tenant reads as unknown, never as editable."""
    operator = _operator()
    operator.tenants.rows["Beta-billing"] = Tenant(
        tenant_id="Beta-billing", operator_id="op-2", display_name="Billing"
    )
    client = _client(operator)
    response = client.patch(
        "/v1/operator/op-1/tenants/Beta-billing", json={"display_name": "Taken"}
    )
    assert response.status_code == 404


def test_patch_user_profile() -> None:
    """Root updates user display name and contact; id and owner stay."""
    client = _seeded()
    _mkuser(client, "u-1")
    response = client.patch(
        "/v1/operator/op-1/users/u-1",
        json={"display_name": "Ada", "contact": "ada@example.com"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["display_name"] == "Ada"
    assert body["contact"] == "ada@example.com"
    assert body["user_id"] == "u-1"
    assert body["operator_id"] == "op-1"


def test_patch_user_unknown_is_404() -> None:
    """Unknown users fail with 404, never an empty row."""
    client = _client(_operator())
    response = client.patch("/v1/operator/op-1/users/ghost", json={"display_name": "Ghost"})
    assert response.status_code == 404


def test_patch_user_foreign_rows_are_404() -> None:
    """Another operator's user reads as unknown, never as editable."""
    operator = _operator()
    operator.users.rows["z-1"] = OperatorUser(user_id="z-1", operator_id="op-2")
    client = _client(operator)
    response = client.patch("/v1/operator/op-1/users/z-1", json={"display_name": "Taken"})
    assert response.status_code == 404
