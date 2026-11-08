"""C12 operator routes: bootstrap signup, root doors, and operator settings contracts over fakes."""

from __future__ import annotations

from operator_harness import (
    _TEST_SECRET,
    _client,
    _empty,
    _mkuser,
    _operator,
    _seeded,
    _signup_payload,
    _sso_config,
)

from inquest.edge.enforcement import PREAUTH_COOKIE
from inquest.operator.auth import mint_preauth, mint_signup_claims


def test_signup_bootstraps_operator_and_signs_root_in() -> None:
    """Root-only signup creates the operator and lands on an operator session."""
    client = _client(_empty())
    created = client.post("/bff/signup", json=_signup_payload())
    assert created.status_code == 201, created.text
    assert created.json()["user_id"] == "op-1"
    assert created.json()["scope"] == "operator"
    assert created.json()["tenant_id"] is None
    session = client.get("/bff/session")
    assert session.status_code == 200
    assert session.json()["scope"] == "operator"


def test_signup_rejects_weak_password() -> None:
    """Short root passwords fail with a field-named error, never a hash."""
    client = _client(_empty())
    body = _signup_payload()
    assert isinstance(body["operator"], dict)
    body["password"] = "short"
    response = client.post("/bff/signup", json=body)
    assert response.status_code == 400
    assert response.json()["kind"] == "invalid_request"


def test_signup_rejects_second_estate() -> None:
    """A second bootstrap fails closed, never a parallel estate."""
    client = _client(_empty())
    first = client.post("/bff/signup", json=_signup_payload())
    assert first.status_code == 201, first.text
    second = client.post("/bff/signup", json=_signup_payload())
    assert second.status_code == 409
    assert second.json()["kind"] == "already_bootstrapped"


def test_signup_rejects_user_shadow_after_bootstrap() -> None:
    """Post-bootstrap, a user id equal to the operator id still fails closed."""
    client = _client(_empty())
    created = client.post("/bff/signup", json=_signup_payload())
    assert created.status_code == 201, created.text
    tenant = client.post("/v1/operator/op-1/tenants", json={"entered": "billing"})
    assert tenant.status_code == 201, tenant.text
    response = client.post(
        "/v1/operator/op-1/users",
        json={
            "user_id": "op-1",
            "tenant_id": "Acme-billing",
            "granted_by": "op-1",
            "reason": "squat",
        },
    )
    assert response.status_code == 400
    assert "operator id" in response.json()["error"]


def test_patch_operator_profile() -> None:
    """Root updates display name and contact; prefix stays."""
    client = _client(_operator())
    response = client.patch(
        "/v1/operator/op-1",
        json={"display_name": "Acme", "contact": "ops@example.com"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["display_name"] == "Acme"
    assert response.json()["tenant_prefix"] == "Apple-"


def test_patch_operator_rejects_prefix_change() -> None:
    """Tenant prefixes are immutable once stamped."""
    client = _client(_operator())
    response = client.patch("/v1/operator/op-1", json={"tenant_prefix": "Beta-"})
    assert response.status_code == 400


def test_patch_operator_foreign_root_forbidden() -> None:
    """Roots never touch another operator's profile."""
    client = _client(_operator())
    created = client.post("/v1/operator", json={"id": "op-9", "tenant_prefix": "Nine-"})
    assert created.status_code == 201, created.text
    response = client.patch("/v1/operator/op-9", json={"display_name": "Nine"})
    assert response.status_code == 403


def test_patch_operator_enables_sso_mechanism() -> None:
    """SSO config plus binding persist; status still off without the secret."""
    client = _client(_operator())
    response = client.patch("/v1/operator/op-1", json=_sso_config())
    assert response.status_code == 200, response.text
    assert response.json()["sso_kind"] == "entra"
    assert client.get("/bff/status").json()["sso_enabled"] is False


def test_patch_operator_rejects_half_pair_and_half_config() -> None:
    """Half subject/issuer and kind-less SSO fields both fail with 400."""
    client = _client(_operator())
    half_pair = client.patch("/v1/operator/op-1", json={"external_subject": "s"})
    assert half_pair.status_code == 400
    half_config = client.patch("/v1/operator/op-1", json={"sso_issuer": "https://x"})
    assert half_config.status_code == 400
    bad_kind = client.patch("/v1/operator/op-1", json={"sso_kind": "saml"})
    assert bad_kind.status_code == 400


def test_operator_secret_enables_sso_status() -> None:
    """Storing the client secret flips the landing SSO flag on."""
    client = _client(_operator())
    patched = client.patch("/v1/operator/op-1", json=_sso_config())
    assert patched.status_code == 200, patched.text
    stored = client.post(
        "/v1/operator/op-1/sso/secret",
        json={"name": "sso-client-secret", "plaintext": "secret-1"},
    )
    assert stored.status_code == 200, stored.text
    assert stored.json() == {"ok": True}
    assert client.get("/bff/status").json()["sso_enabled"] is True


def test_operator_local_switch_refuses_last_door() -> None:
    """Disabling local with no SSO fails closed; with SSO it succeeds."""
    client = _client(_operator())
    refused = client.post("/v1/operator/op-1/local", json={"disabled": True})
    assert refused.status_code == 409
    assert "last root door" in refused.json()["error"]
    assert client.patch("/v1/operator/op-1", json=_sso_config()).status_code == 200
    assert (
        client.post(
            "/v1/operator/op-1/sso/secret",
            json={"name": "sso-client-secret", "plaintext": "secret-1"},
        ).status_code
        == 200
    )
    allowed = client.post("/v1/operator/op-1/local", json={"disabled": True})
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["disabled"] is True


def test_patch_operator_disable_sso_needs_replacement_door() -> None:
    """Disabling SSO with local active succeeds; with local off it fails."""
    client = _client(_operator())
    assert client.patch("/v1/operator/op-1", json=_sso_config()).status_code == 200
    assert (
        client.post(
            "/v1/operator/op-1/sso/secret",
            json={"name": "sso-client-secret", "plaintext": "secret-1"},
        ).status_code
        == 200
    )
    assert client.post("/v1/operator/op-1/local", json={"disabled": True}).status_code == 200
    refused = client.patch("/v1/operator/op-1", json={"disable_sso": True})
    assert refused.status_code == 409
    assert client.post("/v1/operator/op-1/local", json={"disabled": False}).status_code == 200
    allowed = client.patch("/v1/operator/op-1", json={"disable_sso": True})
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["sso_kind"] is None
    assert client.get("/bff/status").json()["sso_enabled"] is False


def test_root_credential_clear_refuses_last_door() -> None:
    """Clearing the root hash without SSO fails closed."""
    client = _client(_operator())
    refused = client.post("/v1/operator/op-1/credential/clear")
    assert refused.status_code == 409


def test_user_external_pairing_and_conflicts() -> None:
    """Half pairs 400; taken subjects and root shadows 409."""
    client = _seeded()
    half = client.post(
        "/v1/operator/op-1/users",
        json={
            "user_id": "u-half",
            "tenant_id": "Apple-billing",
            "granted_by": "op-1",
            "reason": "seed",
            "external_subject": "subject-x",
        },
    )
    assert half.status_code == 400
    first = client.post(
        "/v1/operator/op-1/users",
        json={
            "user_id": "u-1",
            "tenant_id": "Apple-billing",
            "granted_by": "op-1",
            "reason": "seed",
            "external_subject": "subject-1",
            "external_issuer": "https://issuer.example",
        },
    )
    assert first.status_code == 201, first.text
    taken = client.post(
        "/v1/operator/op-1/users",
        json={
            "user_id": "u-2",
            "tenant_id": "Apple-billing",
            "granted_by": "op-1",
            "reason": "seed",
            "external_subject": "subject-1",
            "external_issuer": "https://issuer.example",
        },
    )
    assert taken.status_code == 409
    client.patch("/v1/operator/op-1", json=_sso_config())
    shadow = client.post(
        "/v1/operator/op-1/users",
        json={
            "user_id": "u-3",
            "tenant_id": "Apple-billing",
            "granted_by": "op-1",
            "reason": "seed",
            "external_subject": "subject-1",
            "external_issuer": "https://login.microsoftonline.com/tenant/v2.0",
        },
    )
    assert shadow.status_code == 409


def test_user_external_unlink() -> None:
    """Linked subjects clear through an admin act; twice reports false."""
    client = _seeded()
    created = client.post(
        "/v1/operator/op-1/users",
        json={
            "user_id": "u-1",
            "tenant_id": "Apple-billing",
            "granted_by": "op-1",
            "reason": "seed",
            "external_subject": "subject-1",
            "external_issuer": "https://issuer.example",
        },
    )
    assert created.status_code == 201, created.text
    cleared = client.post("/v1/operator/op-1/users/u-1/external/clear")
    assert cleared.json() == {"cleared": True}
    again = client.post("/v1/operator/op-1/users/u-1/external/clear")
    assert again.json() == {"cleared": False}


def test_signup_sso_binds_root_subject() -> None:
    """SSO bootstrap creates the operator with the ticket subject bound."""
    import asyncio

    ticket = asyncio.run(_mint_claims("https://issuer.example", "subject-9"))
    assert ticket is not None
    client = _client(_empty())
    client.cookies.set("inquest_signup", ticket)
    created = client.post(
        "/bff/signup/sso",
        json={"operator": {"id": "op-9", "tenant_prefix": "Nine-"}},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["scope"] == "operator"
    assert body["tenant_id"] is None
    detail = client.get("/v1/operator/op-9")
    assert detail.status_code == 200
    assert detail.json()["operator"]["external_subject"] == "subject-9"


async def _mint_claims(issuer: str, subject: str) -> str:
    """Signup-claims ticket without an IdP. Test-only minting."""
    return mint_signup_claims(issuer, subject, _TEST_SECRET, 600, "")


def test_session_choices_and_preauth_switch() -> None:
    """Pre-auth ticket lists tenants; the switch mints the tenant session."""
    client = _seeded()
    assert client.post("/v1/operator/op-1/tenants", json={"entered": "ledger"}).status_code == 201
    _mkuser(client, "u-1")
    granted = client.post(
        "/v1/operator/memberships",
        json={
            "tenant_id": "Apple-ledger",
            "user_id": "u-1",
            "granted_by": "op-1",
            "reason": "coverage",
        },
    )
    assert granted.status_code == 201, granted.text
    client.cookies.set(PREAUTH_COOKIE, mint_preauth("u-1", "local", _TEST_SECRET, 600))
    choices = client.get("/bff/session/choices")
    assert choices.status_code == 200, choices.text
    assert {row["tenant_id"] for row in choices.json()["tenants"]} == {
        "Apple-billing",
        "Apple-ledger",
    }
    switched = client.post("/bff/session/tenant", json={"tenant_id": "Apple-ledger"})
    assert switched.status_code == 200, switched.text
    assert switched.json()["tenant_id"] == "Apple-ledger"
    assert switched.json()["scope"] == "tenant"
    bare = _client(_operator())
    assert bare.get("/bff/session/choices").status_code == 401
