"""C12 operator routes: org capture runs, strikes, and polling over fakes."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from operator_harness import (
    FakeClone,
    FakeGitHub,
    _cloned,
    _githubed,
    _mkuser,
    _org_app,
    _poll_run,
    _seeded,
    _tenant_client,
)


def test_org_capture_run_captures_mixed_case_roster(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One shot clones the roster, lowercases anchors, flags provisional rows."""
    monkeypatch.setenv("INQUEST_CLONE_BASE", str(tmp_path / "checkouts"))
    github = FakeGitHub(
        orgs=("acme",),
        repos={"acme": ("Acme/Shop", "acme/ledger")},
        ids={"Acme/Shop": "7", "acme/ledger": "8"},
    )
    client = _cloned(_githubed(_seeded(), github), FakeClone())
    _org_app(client)
    started = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/orgs/capture",
        json={"org": "acme"},
    )
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    final = _poll_run(client, run_id)
    assert final["state"] == "done"
    assert final["truncated"] is False
    by_root = {row["repo_root"]: row for row in final["outcomes"]}
    assert by_root["acme/shop"]["outcome"] == "captured"
    assert by_root["acme/shop"]["display_root"] == "Acme/Shop"
    assert by_root["acme/ledger"]["outcome"] == "captured"
    rows = client.get("/v1/operator/op-1/tenants/Apple-billing/repos")
    recorded = {row["repo_root"]: row for row in rows.json()}
    assert recorded["acme/shop"]["evidence"]["provisional"] is True
    assert recorded["acme/shop"]["evidence"]["remote_id"] == "7"


def test_org_capture_refused_on_dead_token() -> None:
    """A dead token refuses the run before enumeration burns the roster."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    _org_app(client, credential="github")
    client.app.state.github_client = FakeGitHub(broken=True)
    started = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/orgs/capture",
        json={"org": "acme", "credential": "github"},
    )
    assert started.status_code == 202, started.text
    final = _poll_run(client, started.json()["run_id"])
    assert final["state"] == "refused"
    assert final["outcomes"] == []


def test_org_capture_auth_strike_abort_lists_group() -> None:
    """Repeated auth failures stop burning the roster; the group stays listed."""
    github = FakeGitHub(
        orgs=("acme",),
        repos={"acme": ("acme/a", "acme/b", "acme/c", "acme/d")},
    )
    client = _cloned(_githubed(_seeded(), github), FakeClone(broken="auth"))
    _org_app(client)
    started = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/orgs/capture",
        json={"org": "acme"},
    )
    assert started.status_code == 202, started.text
    final = _poll_run(client, started.json()["run_id"])
    assert final["state"] == "done"
    assert len(final["outcomes"]) == 4
    kinds = {row["outcome"] for row in final["outcomes"]}
    assert kinds <= {"auth_failed", "skipped_auth"}
    assert sum(1 for row in final["outcomes"] if row["outcome"] == "auth_failed") >= 1
    assert not [row for row in final["outcomes"] if row["outcome"] == "captured"]


def test_org_capture_transfer_names_surviving_root() -> None:
    """A renamed org member does not duplicate the recorded survivor."""
    github = FakeGitHub(
        orgs=("acme",),
        repos={"acme": ("acme/shop-new",)},
        ids={"acme/shop-new": "42"},
    )
    client = _cloned(_githubed(_seeded(), github), FakeClone())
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
    _org_app(client)
    started = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/orgs/capture",
        json={"org": "acme"},
    )
    assert started.status_code == 202, started.text
    final = _poll_run(client, started.json()["run_id"])
    (outcome,) = final["outcomes"]
    assert outcome["outcome"] == "transferred"
    assert "acme/shop" in outcome["detail"]


def test_org_capture_provisional_services_warn_at_validate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Mined-but-unadopted services warn; they never block review."""
    monkeypatch.setenv("INQUEST_CLONE_BASE", str(tmp_path / "checkouts"))
    client = _cloned(
        _githubed(
            _seeded(),
            FakeGitHub(orgs=("acme",), repos={"acme": ("acme/shop",)}),
        ),
        FakeClone(),
    )
    _org_app(client)
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={"name": "ledger", "repos": ["acme/shop"], "services": ["shop"]},
    )
    assert created.status_code == 201, created.text
    started = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/orgs/capture",
        json={"org": "acme"},
    )
    assert started.status_code == 202, started.text
    _poll_run(client, started.json()["run_id"])
    checked = client.post("/v1/operator/op-1/tenants/Apple-billing/applications/ledger/validate")
    assert checked.status_code == 200, checked.text
    assert any(
        finding["code"] == "provisional-services" and finding["severity"] == "warning"
        for finding in checked.json()
    )


def test_scan_branch_override_needs_credential() -> None:
    """On-demand branch clones never ride an anonymous request."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "acme/shop", "services": ["api"], "datasources": ["db"]},
    )
    assert created.status_code == 201, created.text
    from inquest.runtime.git_clone import clone_base

    dest = clone_base() / "op-1" / "Apple-billing" / "acme" / "shop"
    dest.mkdir(parents=True, exist_ok=True)
    try:
        response = client.post(
            "/v1/operator/op-1/tenants/Apple-billing/repos/scan",
            json={"remote": "acme/shop", "branch": "blue"},
        )
        assert response.status_code == 400
        assert "credential" in response.json()["error"]
    finally:
        # Earlier tests may leave seeded files under the shared checkout
        # dir (execution order shuffles); remove the tree, not just the dir.
        shutil.rmtree(dest, ignore_errors=True)


def test_member_validates_and_polls_but_never_approves() -> None:
    """Findings and run status read open; datasource approval stays admin."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications", json={"name": "shop"}
    )
    assert created.status_code == 201, created.text
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(client, "u-9")
    checked = member.post("/v1/operator/op-1/tenants/Apple-billing/applications/shop/validate")
    assert checked.status_code == 200, checked.text
    refused = member.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/datasources/approve",
        json={"datasource_id": "db", "dialect": "postgresql", "credential": "github"},
    )
    assert refused.status_code == 403
    ghost = member.get("/v1/operator/op-1/tenants/Apple-billing/orgs/captures/nope")
    assert ghost.status_code == 404
