"""C12 operator routes: repo capture, patches, scans, and member reads contracts over fakes."""

from __future__ import annotations

from pathlib import Path

import pytest
from operator_harness import (
    _SHOP,
    FakeClone,
    FakeGitHub,
    _captured,
    _client,
    _cloned,
    _credentialed,
    _githubed,
    _mkuser,
    _operator,
    _real_checkout,
    _scratch_checkout,
    _seeded,
    _tenant_client,
)


def test_repo_capture_round_trip() -> None:
    """Capture clones for evidence and records asserted services with revision."""
    clone = FakeClone()
    client = _cloned(_githubed(_seeded(), FakeGitHub()), clone)
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "https://github.com/acme/shop",
            "services": ["api"],
            "datasources": ["db"],
            "summary": "Shop monolith.",
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["repo_root"] == "acme/shop"
    assert body["services"] == ["api"]
    assert body["source_revision"] == "abc123"
    assert clone.calls == ["https://github.com/acme/shop"]
    second = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "acme/shop", "services": ["api"], "datasources": ["db"]},
    )
    assert second.status_code == 201, second.text
    assert second.json()["repo_root"] == "acme/shop"
    assert clone.calls == [
        "https://github.com/acme/shop",
        "https://github.com/acme/shop",
    ]


def test_repo_capture_mines_when_services_empty() -> None:
    """Empty services/datasources mine from the checkout and record provisional."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "https://github.com/acme/shop"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["repo_root"] == "acme/shop"
    assert body["services"] == ["shop"]
    assert body["evidence"]["provisional"] is True
    assert body["evidence"]["mined_services"] == ["shop"]


def test_repo_patch_empty_lists_leave_fields_unchanged() -> None:
    """Empty services/datasources can never be written, so PATCH treats them as no-change."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "https://github.com/acme/shop",
            "services": ["api"],
            "datasources": ["db"],
        },
    )
    assert created.status_code == 201, created.text
    patched = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop",
        json={"services": [], "datasources": [], "summary": "Still the shop."},
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["services"] == ["api"]
    assert body["datasources"] == ["db"]
    assert body["summary"] == "Still the shop."


def test_repo_patch_stores_datasource_schemas_and_ignores() -> None:
    """Per-repo datasource mappings and explicit ignores persist through PATCH."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "https://github.com/acme/shop",
            "services": ["api"],
            "datasources": ["db"],
        },
    )
    assert created.status_code == 201, created.text
    patched = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop",
        json={
            "datasource_schemas": {"billing": ["public", "private"]},
            "ignored_findings": ["unbound-datasource"],
        },
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["datasource_schemas"] == {"billing": ["private", "public"]}
    assert body["ignored_findings"] == ["unbound-datasource"]


def test_repo_patch_rejects_blank_datasource_mapping() -> None:
    """Blank datasource ids, schemas, or ignore codes fail closed, never dropped."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "https://github.com/acme/shop",
            "services": ["api"],
            "datasources": ["db"],
        },
    )
    assert created.status_code == 201, created.text
    blank_id = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop",
        json={"datasource_schemas": {"  ": ["public"]}},
    )
    assert blank_id.status_code == 400, blank_id.text
    blank_schema = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop",
        json={"datasource_schemas": {"billing": [" "]}},
    )
    assert blank_schema.status_code == 400, blank_schema.text
    blank_ignore = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop",
        json={"ignored_findings": [" "]},
    )
    assert blank_ignore.status_code == 400, blank_ignore.text


def test_validate_flags_unbound_datasource_until_ignored() -> None:
    """Unknown datasource claims error; an explicit ignore clears them."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    _credentialed(client)
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={
            "name": "shop",
            "repos": ["acme/shop"],
            "services": ["api"],
            "credential": "github",
            "orgs": ["acme"],
            "systems": [
                {
                    "datasource_id": "billing",
                    "dialect": "postgresql",
                    "credential": "github",
                    "schemas": "public",
                    "tables": "",
                    "verified": "true",
                }
            ],
        },
    )
    assert created.status_code == 201, created.text
    captured = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "https://github.com/acme/shop",
            "services": ["api"],
            "datasources": ["db"],
        },
    )
    assert captured.status_code == 201, captured.text
    patched = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop",
        json={"datasource_schemas": {"ghost-db": ["public"]}},
    )
    assert patched.status_code == 200, patched.text
    checked = client.post("/v1/operator/op-1/tenants/Apple-billing/applications/shop/validate")
    assert checked.status_code == 200, checked.text
    codes = [finding["code"] for finding in checked.json()]
    assert "unbound-datasource" in codes
    ignored = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop",
        json={"ignored_findings": ["unbound-datasource"]},
    )
    assert ignored.status_code == 200, ignored.text
    rechecked = client.post("/v1/operator/op-1/tenants/Apple-billing/applications/shop/validate")
    assert rechecked.status_code == 200, rechecked.text
    assert "unbound-datasource" not in [finding["code"] for finding in rechecked.json()]


def test_repo_capture_rejects_bare_name() -> None:
    """Single-segment names are not clonable remotes."""
    client = _cloned(_seeded(), FakeClone())
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "shop", "services": ["api"], "datasources": ["db"]},
    )
    assert response.status_code == 400


def test_repo_capture_dead_token_is_400() -> None:
    """Provider-side revocation fails as invalid, never as outage."""
    clone = FakeClone(broken="auth")
    client = _cloned(_githubed(_seeded(), FakeGitHub()), clone)
    _credentialed(client)
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "https://github.com/acme/shop",
            "services": ["api"],
            "datasources": ["db"],
            "credential": "github",
        },
    )
    assert response.status_code == 400
    assert response.json()["error"] == "stored token is no longer valid"


def test_repo_capture_member_is_forbidden() -> None:
    """Capture clones and writes, so members never trigger it."""
    client = _seeded()
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(client, "u-9")
    response = member.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "https://github.com/acme/shop", "services": ["api"], "datasources": ["db"]},
    )
    assert response.status_code == 403


def test_repo_scan_reports_capabilities(monkeypatch, tmp_path) -> None:
    """Scan reads a captured checkout and proposes capture content."""
    monkeypatch.setenv("INQUEST_CLONE_BASE", str(tmp_path / "checkouts"))
    _scratch_checkout(tmp_path / "checkouts")
    client = _client(_operator())
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/scan", json={"remote": "acme/shop"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["repo_root"] == "acme/shop"
    assert len(body["revision"]) == 40
    assert "python" in body["languages"]
    assert "oracle" in body["datasource_kinds"]
    assert "oracle" in body["proposed_datasources"]
    assert body["calls_observed"] >= 0
    assert {"name": "shop", "source": "artifactId in pom.xml"} in body["proposed_services"]


def test_repo_scan_unknown_checkout_is_404(monkeypatch, tmp_path) -> None:
    """Scan of a never-cloned repo fails closed, never an empty report."""
    monkeypatch.setenv("INQUEST_CLONE_BASE", str(tmp_path / "checkouts"))
    client = _client(_operator())
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/scan", json={"remote": "acme/ghost"}
    )
    assert response.status_code == 404


def test_repo_apply_and_list_round_trip() -> None:
    """Apply writes curated content; the tenant list reads it back."""
    client = _client(_operator())
    _captured(client, "acme/shop")
    updated = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop",
        json={"datasources": ["oracle"], "owns": ["orders"]},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["datasources"] == ["oracle"]
    assert updated.json()["owns"] == ["orders"]
    listed = client.get("/v1/operator/op-1/tenants/Apple-billing/repos")
    assert listed.status_code == 200, listed.text
    assert [row["repo_root"] for row in listed.json()] == ["acme/shop"]


def test_repo_scan_member_reads_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scans are pure reads, so members run them; strangers still fail closed."""
    _real_checkout(tmp_path, monkeypatch, _SHOP)
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    from inquest.registry.assembly import onboard_repository

    stored = onboard_repository(
        "Apple-billing", "acme/shop", "shop", ("api",), ("db",), "Shop.", ()
    )
    import asyncio

    asyncio.run(client.app.state.operator_services.registry.record(stored))
    member = _tenant_client(client, "u-9")
    assert (
        member.post(
            "/v1/operator/op-1/tenants/Apple-billing/repos/scan",
            json={"remote": "acme/shop"},
        ).status_code
        == 403
    )
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    response = member.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/scan", json={"remote": "acme/shop"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["repo_root"] == "acme/shop"


def test_canonical_root_lowercases_case_variants() -> None:
    """Provider identity is case-insensitive; canonical form says so once."""
    from inquest.edge.routes_operator import _canonical_root

    assert _canonical_root("Acme/Shop") == "acme/shop"
    assert _canonical_root("https://github.com/Acme/Shop.git") == "acme/shop"
    assert _canonical_root("git@github.com:ACME/shop.git") == "acme/shop"


def test_repo_capture_records_lowercase_root_and_display() -> None:
    """Typed form renders; lowercase anchors, paths, and lookups."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "Acme/Shop", "services": ["api"], "datasources": ["db"]},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["repo_root"] == "acme/shop"
    assert body["evidence"]["display_root"] == "Acme/Shop"


def test_repo_capture_transfer_conflict_names_survivor() -> None:
    """A second root claiming a recorded provider id fails closed with its name."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    first = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "acme/shop",
            "services": ["api"],
            "datasources": ["db"],
            "remote_id": "42",
        },
    )
    assert first.status_code == 201, first.text
    second = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "acme/shop2",
            "services": ["api"],
            "datasources": ["db"],
            "remote_id": "42",
        },
    )
    assert second.status_code == 409
    assert "acme/shop" in second.json()["error"]


def test_repo_capture_lock_contention_fails_closed() -> None:
    """A held destination refuses the second writer instead of racing it."""
    from inquest.runtime.git_clone import clone_base

    dest = clone_base() / "Apple-billing" / "acme" / "locked"
    marker = dest.parent / "locked.lock"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("holder")
    try:
        client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
        response = client.post(
            "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
            json={"remote": "acme/locked", "services": ["api"], "datasources": ["db"]},
        )
        assert response.status_code == 409
    finally:
        marker.unlink(missing_ok=True)


def test_member_reads_captured_repos_but_never_captures() -> None:
    """Reads are member-open; the clone act stays admin-only."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "acme/shop", "services": ["api"], "datasources": ["db"]},
    )
    assert created.status_code == 201, created.text
    member = _tenant_client(client, "u-9")
    # NOTE: u-9 does not exist here; the gate rejects unknown members first.
    assert member.get("/v1/operator/op-1/tenants/Apple-billing/repos").status_code == 403
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    listed = member.get("/v1/operator/op-1/tenants/Apple-billing/repos")
    assert listed.status_code == 200, listed.text
    assert [row["repo_root"] for row in listed.json()] == ["acme/shop"]
    refused = member.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "acme/ledger", "services": ["api"], "datasources": ["db"]},
    )
    assert refused.status_code == 403
