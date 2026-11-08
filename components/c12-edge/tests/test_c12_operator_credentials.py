"""C12 operator routes: credential intake, storage, and revocation contracts over fakes."""

from __future__ import annotations

from operator_harness import (
    _DSN,
    FakeDbProbe,
    FakeGitHub,
    _client,
    _dbed,
    _githubed,
    _mkuser,
    _operator,
    _seeded,
    _tenant_client,
)


def test_credential_submit_and_list_round_trip() -> None:
    """Verified tokens store by name; listing describes without secrets."""
    client = _githubed(_client(_operator()), FakeGitHub())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/credentials",
        json={"name": "github", "token": "gho_good"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["scopes"] == ["repo"]
    assert "token" not in created.text
    listed = client.get("/v1/operator/op-1/tenants/Apple-billing/credentials")
    assert listed.status_code == 200, listed.text
    (row,) = listed.json()
    assert row["name"] == "github"
    assert row["provider"] == "github"


def test_credential_submit_rejects_bad_token() -> None:
    """Rejected tokens fail the intake with no row written."""
    client = _githubed(_client(_operator()), FakeGitHub(broken=True))
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/credentials",
        json={"name": "github", "token": "gho_bad"},
    )
    assert response.status_code == 400
    listed = client.get("/v1/operator/op-1/tenants/Apple-billing/credentials")
    assert listed.json() == []


def test_credential_submit_db_probes_then_stores() -> None:
    """Probed DSNs store as provider db; listing describes without secrets."""
    probe = FakeDbProbe()
    client = _dbed(_client(_operator()), probe)
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/credentials",
        json={"name": "billing", "token": _DSN, "provider": "db"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["provider"] == "db"
    assert created.json()["scopes"] == []
    assert "s3cret" not in created.text
    assert probe.attempts == [(_DSN, "postgresql")]
    listed = client.get("/v1/operator/op-1/tenants/Apple-billing/credentials")
    (row,) = listed.json()
    assert row["name"] == "billing"
    assert row["provider"] == "db"


def test_credential_submit_db_rejects_unknown_provider() -> None:
    """The provider vocabulary is closed; anything else fails validation."""
    client = _client(_operator())
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/credentials",
        json={"name": "billing", "token": _DSN, "provider": "s3"},
    )
    assert response.status_code == 400
    assert response.json()["kind"] == "invalid_request"


def test_credential_submit_db_rejects_bare_scheme() -> None:
    """DSNs without an explicit driver scheme refuse before any probe."""
    probe = FakeDbProbe()
    client = _dbed(_client(_operator()), probe)
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/credentials",
        json={
            "name": "billing",
            "token": "postgresql://billing_ro:s3cret@db.internal:5432/billing",
            "provider": "db",
        },
    )
    assert response.status_code == 400
    assert probe.attempts == []
    listed = client.get("/v1/operator/op-1/tenants/Apple-billing/credentials")
    assert listed.json() == []


def test_credential_submit_db_maps_probe_failures() -> None:
    """Refused probes are 400, timeouts 504, unreachable 502; nothing is stored."""
    for reason, status in (("refused", 400), ("timeout", 504), ("unavailable", 502)):
        probe = FakeDbProbe(reason=reason)
        client = _dbed(_client(_operator()), probe)
        response = client.post(
            "/v1/operator/op-1/tenants/Apple-billing/credentials",
            json={"name": "billing", "token": _DSN, "provider": "db"},
        )
        assert response.status_code == status, (reason, response.text)
        assert probe.attempts == [(_DSN, "postgresql")]
        listed = client.get("/v1/operator/op-1/tenants/Apple-billing/credentials")
        assert listed.json() == []


def test_credential_submit_db_fail_closed_without_backend() -> None:
    """No Bao backend means 503 before any probe attempt."""
    probe = FakeDbProbe()
    client = _dbed(_client(_operator(db_supported=False)), probe)
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/credentials",
        json={"name": "billing", "token": _DSN, "provider": "db"},
    )
    assert response.status_code == 503
    assert probe.attempts == []
    listed = client.get("/v1/operator/op-1/tenants/Apple-billing/credentials")
    assert listed.json() == []


def test_credential_member_lists_but_never_stores() -> None:
    """Members read credential names for the datasource form; writes stay admin."""
    client = _seeded()
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(_githubed(client, FakeGitHub()), "u-9")
    response = member.post(
        "/v1/operator/op-1/tenants/Apple-billing/credentials",
        json={"name": "github", "token": "gho_good"},
    )
    assert response.status_code == 403
    listed = member.get("/v1/operator/op-1/tenants/Apple-billing/credentials")
    assert listed.status_code == 200, listed.text
    assert listed.json() == []


def test_credential_revoke_round_trip() -> None:
    """Revocation is idempotent; absent rows report revoked=false."""
    client = _githubed(_client(_operator()), FakeGitHub())
    client.post(
        "/v1/operator/op-1/tenants/Apple-billing/credentials",
        json={"name": "github", "token": "gho_good"},
    )
    first = client.delete("/v1/operator/op-1/tenants/Apple-billing/credentials/github")
    assert first.json() == {"revoked": True}
    second = client.delete("/v1/operator/op-1/tenants/Apple-billing/credentials/github")
    assert second.json() == {"revoked": False}
