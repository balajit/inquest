"""C12 operator routes: inventory listing and its failure paths contracts over fakes."""

from __future__ import annotations

from operator_harness import (
    FakeGitHub,
    _client,
    _githubed,
    _mkuser,
    _operator,
    _seeded,
    _tenant_client,
)


def test_inventory_lists_orgs_with_repos() -> None:
    """Inventory enumerates orgs and their repos without storing anything."""
    client = _githubed(
        _client(_operator()),
        FakeGitHub(orgs=("acme",), repos={"acme": ("acme/shop", "acme/ledger")}),
    )
    client.post(
        "/v1/operator/op-1/tenants/Apple-billing/credentials",
        json={"name": "github", "token": "gho_good"},
    )
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/inventory", json={"credential": "github"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["truncated"] is False
    (org,) = body["orgs"]
    assert org["login"] == "acme"
    assert [row["full_name"] for row in org["repos"]] == ["acme/shop", "acme/ledger"]
    assert org["repos"][0]["default_branch"] == "main"


def test_inventory_dead_token_is_400() -> None:
    """A token revoked provider-side fails as invalid, never as outage."""
    client = _githubed(_client(_operator()), FakeGitHub())
    client.post(
        "/v1/operator/op-1/tenants/Apple-billing/credentials",
        json={"name": "github", "token": "gho_good"},
    )
    stale = _githubed(client, FakeGitHub(broken=True, failure="github rejected the token"))
    response = stale.post(
        "/v1/operator/op-1/tenants/Apple-billing/inventory", json={"credential": "github"}
    )
    assert response.status_code == 400
    assert response.json()["error"] == "stored token is no longer valid"


def test_inventory_unknown_credential_is_404() -> None:
    """Inventory without a stored token fails closed, never live."""
    client = _githubed(_client(_operator()), FakeGitHub())
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/inventory", json={"credential": "ghost"}
    )
    assert response.status_code == 404


def test_inventory_member_is_forbidden() -> None:
    """Inventory runs on stored tokens, so members never trigger it."""
    client = _seeded()
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(_githubed(client, FakeGitHub()), "u-9")
    response = member.post(
        "/v1/operator/op-1/tenants/Apple-billing/inventory", json={"credential": "github"}
    )
    assert response.status_code == 403
