"""C12 operator routes: application profiles, candidates, and validation contracts over fakes."""

from __future__ import annotations

from pathlib import Path

import pytest
from operator_harness import (
    FakeClone,
    FakeGitHub,
    _candidate_app,
    _candidate_client,
    _captured,
    _client,
    _cloned,
    _credentialed,
    _githubed,
    _mkuser,
    _operator,
    _poll_run,
    _seeded,
    _tenant_client,
)


def test_application_create_and_list_round_trip() -> None:
    """Admins onboard applications; members read the tenant's list."""
    client = _seeded()
    _mkuser(client, "u-1", granter="op-1", is_admin="admin")
    admin = _tenant_client(client, "u-1")
    created = admin.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={"name": "shop", "repos": ["shop"], "owner_team": "checkout"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == "shop"
    assert body["tenant_id"] == "Apple-billing"
    assert body["status"] == "draft"
    listed = admin.get("/v1/operator/op-1/tenants/Apple-billing/applications")
    assert listed.status_code == 200, listed.text
    assert [row["name"] for row in listed.json()] == ["shop"]


def test_application_delete_removes_profile_and_keeps_registry() -> None:
    """Admins delete profiles; captured repos stay as evidence."""
    client = _seeded()
    _mkuser(client, "u-1", granter="op-1", is_admin="admin")
    admin = _tenant_client(client, "u-1")
    created = admin.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={"name": "shop", "repos": ["shop"]},
    )
    assert created.status_code == 201, created.text
    _captured(client, "shop")
    removed = admin.delete("/v1/operator/op-1/tenants/Apple-billing/applications/shop")
    assert removed.status_code == 200, removed.text
    assert removed.json() == {"deleted": True}
    listed = admin.get("/v1/operator/op-1/tenants/Apple-billing/applications")
    assert listed.status_code == 200, listed.text
    assert listed.json() == []
    repos = admin.get("/v1/operator/op-1/tenants/Apple-billing/repos")
    assert repos.status_code == 200, repos.text
    assert [row["repo_root"] for row in repos.json()] == ["shop"]
    removed_again = admin.delete("/v1/operator/op-1/tenants/Apple-billing/applications/shop")
    assert removed_again.status_code == 200, removed_again.text
    assert removed_again.json() == {"deleted": False}


def test_application_delete_rejects_member_and_unknown_tenant() -> None:
    """Members never delete profiles; unknown tenants fail with 404."""
    client = _seeded()
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(client, "u-9")
    response = member.delete("/v1/operator/op-1/tenants/Apple-billing/applications/shop")
    assert response.status_code == 403
    admin = _client(_operator())
    ghost = admin.delete("/v1/operator/op-1/tenants/Apple-ghost/applications/shop")
    assert ghost.status_code == 404


def test_application_create_enumerates_org_inline() -> None:
    """Saving a profile with orgs lists, persists, and returns the roster."""
    body = _candidate_app(_candidate_client(), orgs=["acme"])
    assert body["name"] == "shop"
    assert body["orgs"] == ["acme"]
    (report,) = body["enumerated"]
    assert report["org"] == "acme"
    assert report["known"] == 2 and report["new"] == 2 and report["stale"] == 0
    assert report["error"] == ""
    client = _candidate_client()
    _credentialed(client)
    _candidate_app(client, orgs=["acme"])
    listed = client.get("/v1/operator/op-1/tenants/Apple-billing/applications/shop/candidates")
    assert listed.status_code == 200, listed.text
    rows = listed.json()
    assert [row["repo_root"] for row in rows] == ["acme/ledger", "acme/shop"]
    assert all(row["stage"] == "known" and row["selected"] is False for row in rows)


def test_application_create_normalizes_url_org_and_rejects_bad() -> None:
    """Full org URLs reduce to logins; non-logins fail the save."""
    body = _candidate_app(_candidate_client(), orgs=["https://github.com/acme"])
    assert body["orgs"] == ["acme"]
    client = _candidate_client()
    _credentialed(client)
    bad = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={"name": "bad", "credential": "github", "orgs": ["acme/shop"]},
    )
    assert bad.status_code == 400, bad.text
    missing = client.get("/v1/operator/op-1/tenants/Apple-billing/applications/bad/candidates")
    assert missing.status_code == 404


def test_enumerate_route_refreshes_and_reports() -> None:
    """Explicit refresh upserts new rows and marks vanished ones stale."""
    client = _candidate_client()
    _candidate_app(client, orgs=["acme"])
    client.app.state.github_client = FakeGitHub(
        orgs=("acme",), repos={"acme": ("acme/shop", "acme/new")}
    )
    refreshed = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/orgs/acme/enumerate"
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json() == {
        "org": "acme",
        "known": 2,
        "new": 1,
        "stale": 1,
        "truncated": False,
        "error": "",
    }
    bad_org = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/orgs/acme/shop/enumerate"
    )
    assert bad_org.status_code == 404
    ghost = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/ghost/orgs/acme/enumerate"
    )
    assert ghost.status_code == 404


def test_enumerate_route_refuses_without_usable_credential() -> None:
    """No credential, or a dead token, reports instead of snapshotting."""
    client = _candidate_client()
    _candidate_app(client, orgs=[], credential="")
    naked = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/orgs/acme/enumerate"
    )
    assert naked.status_code == 400, naked.text
    assert "no credential" in naked.json()["error"]
    _credentialed(client, name="dead")
    patched = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop",
        json={"credential": "dead", "orgs": ["acme"]},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["enumerated"][0]["new"] == 2
    client.app.state.github_client = FakeGitHub(broken=True)
    dead = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/orgs/acme/enumerate"
    )
    assert dead.status_code == 400, dead.text


def test_candidate_select_scopes() -> None:
    """Explicit roots, one org, or everything; in-flight rows never flip."""
    client = _candidate_client()
    _candidate_app(client, orgs=["acme", "globex"])
    base = "/v1/operator/op-1/tenants/Apple-billing/applications/shop/candidates/select"
    everything = client.patch(base, json={"value": True})
    assert everything.status_code == 200, everything.text
    assert everything.json() == {"changed": 3}
    one = client.patch(base, json={"repo_roots": ["acme/shop"], "value": False})
    assert one.json() == {"changed": 1}
    scoped = client.patch(base, json={"org": "globex", "value": False})
    assert scoped.json() == {"changed": 1}
    bad_scope = client.patch(base, json={"org": "acme/shop", "value": True})
    assert bad_scope.status_code == 400
    listed = client.get("/v1/operator/op-1/tenants/Apple-billing/applications/shop/candidates")
    selected = {row["repo_root"] for row in listed.json() if row["selected"]}
    assert selected == {"acme/ledger"}


def test_candidate_member_reads_admin_writes() -> None:
    """Members read candidates but never select, enumerate, or process."""
    client = _candidate_client()
    _candidate_app(client, orgs=["acme"])
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(client, "u-9")
    listed = member.get("/v1/operator/op-1/tenants/Apple-billing/applications/shop/candidates")
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 2
    base = "/v1/operator/op-1/tenants/Apple-billing/applications/shop"
    assert member.patch(f"{base}/candidates/select", json={"value": True}).status_code == 403
    assert member.post(f"{base}/orgs/acme/enumerate").status_code == 403
    assert member.post(f"{base}/process", json={}).status_code == 403


def test_process_claims_selected_and_records(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Selected rows chain clone to record; profile repos union the roots."""
    monkeypatch.setenv("INQUEST_CLONE_BASE", str(tmp_path / "checkouts"))
    client = _candidate_client()
    _candidate_app(client, orgs=["acme"])
    dest = tmp_path / "checkouts" / "op-1" / "Apple-billing" / "acme" / "shop"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "application.properties").write_text(
        "spring.datasource.url=jdbc:oracle:thin:@db:1521/xe\n", encoding="utf-8"
    )
    (dest / "pom.xml").write_text(
        "<project><artifactId>shop</artifactId></project>", encoding="utf-8"
    )
    base = "/v1/operator/op-1/tenants/Apple-billing/applications/shop"
    selected = client.patch(
        f"{base}/candidates/select", json={"repo_roots": ["acme/shop"], "value": True}
    )
    assert selected.json() == {"changed": 1}
    started = client.post(f"{base}/process", json={})
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    final = _poll_run(client, run_id)
    assert final["state"] == "done"
    by_root = {row["repo_root"]: row for row in final["outcomes"]}
    assert by_root["acme/shop"]["outcome"] == "captured"
    assert final["stages"] == {"captured": 1, "known": 1}
    candidates = {row["repo_root"]: row for row in final["candidates"]}
    assert candidates["acme/shop"]["stage"] == "done"
    assert candidates["acme/shop"]["outcome"] == "captured"
    assert candidates["acme/ledger"]["stage"] == "known"
    repos = client.get("/v1/operator/op-1/tenants/Apple-billing/repos")
    assert "acme/shop" in [row["repo_root"] for row in repos.json()]
    recorded = {row["repo_root"]: row for row in repos.json()}["acme/shop"]
    assert recorded["evidence"]["provisional"] is False
    assert recorded["evidence"]["analyzed"] is True
    assert recorded["evidence"]["mined_services"] == ["shop"]
    assert recorded["evidence"]["catalog_ensured"] == ["oracle"]
    profile = client.get("/v1/operator/op-1/tenants/Apple-billing/applications")
    shop = [row for row in profile.json() if row["name"] == "shop"][0]
    assert "acme/shop" in shop["repos"]


def test_process_records_mined_datasource_claims() -> None:
    """The chain stores JNDI-matched datasource ids for author review."""
    github = FakeGitHub(orgs=("acme",), repos={"acme": ("acme/shop",)})
    client = _cloned(_githubed(_seeded(), github), FakeClone(seed_jndi="billing"))
    _credentialed(client)
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/datasources",
        json={"datasource_id": "billing", "credential": "github", "schemas": ["public"]},
    )
    assert created.status_code == 201, created.text
    _candidate_app(client, orgs=["acme"])
    base = "/v1/operator/op-1/tenants/Apple-billing/applications/shop"
    selected = client.patch(
        f"{base}/candidates/select", json={"repo_roots": ["acme/shop"], "value": True}
    )
    assert selected.json() == {"changed": 1}
    started = client.post(f"{base}/process", json={})
    assert started.status_code == 202, started.text
    final = _poll_run(client, started.json()["run_id"])
    assert final["state"] == "done"
    repos = client.get("/v1/operator/op-1/tenants/Apple-billing/repos")
    recorded = {row["repo_root"]: row for row in repos.json()}["acme/shop"]
    assert recorded["evidence"]["analyzed"] is True
    assert recorded["datasource_schemas"] == {"billing": []}
    checked = client.post(f"{base}/validate")
    assert checked.status_code == 200, checked.text
    assert "unbound-datasource" not in [finding["code"] for finding in checked.json()]


def test_process_rejects_empty_selection_and_dead_token() -> None:
    """Nothing selected, or no live credential, fails before anything queues."""
    client = _candidate_client()
    _candidate_app(client, orgs=["acme"])
    base = "/v1/operator/op-1/tenants/Apple-billing/applications/shop"
    empty = client.post(f"{base}/process", json={})
    assert empty.status_code == 400, empty.text
    assert "nothing selected" in empty.json()["error"]
    unlinked = client.patch(f"{base}", json={"credential": ""})
    assert unlinked.status_code == 200, unlinked.text
    assert unlinked.json()["credential"] == ""
    client.patch(f"{base}/candidates/select", json={"value": True})
    assert client.post(f"{base}/process", json={}).status_code == 400
    linked = client.patch(f"{base}", json={"credential": "github"})
    assert linked.status_code == 200, linked.text
    client.app.state.github_client = FakeGitHub(broken=True)
    assert client.post(f"{base}/process", json={}).status_code == 400


def test_patch_disclaims_org_drops_snapshots() -> None:
    """Removing an org deletes its snapshots; kept orgs stay untouched."""
    client = _candidate_client()
    _candidate_app(client, orgs=["acme", "globex"])
    listed = client.get("/v1/operator/op-1/tenants/Apple-billing/applications/shop/candidates")
    assert len(listed.json()) == 3
    patched = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop",
        json={"orgs": ["acme"]},
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["orgs"] == ["acme"]
    assert {report["org"] for report in body["enumerated"]} == {"acme"}
    remaining = client.get("/v1/operator/op-1/tenants/Apple-billing/applications/shop/candidates")
    assert [row["org"] for row in remaining.json()] == ["acme", "acme"]


def test_application_create_rejects_member() -> None:
    """Plain members read applications but never onboard them."""
    client = _seeded()
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(client, "u-9")
    response = member.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications", json={"name": "shop"}
    )
    assert response.status_code == 403


def test_application_create_rejects_unknown_tenant() -> None:
    """Unknown tenants fail with 404, never an empty row."""
    client = _client(_operator())
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-ghost/applications", json={"name": "shop"}
    )
    assert response.status_code == 404


def test_application_create_rejects_blank_name() -> None:
    """Application names are non-blank after stripping."""
    client = _client(_operator())
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications", json={"name": "   "}
    )
    assert response.status_code == 400


def test_application_foreign_operator_is_403() -> None:
    """Roots never touch another operator's tenants."""
    client = _client(_operator())
    response = client.post(
        "/v1/operator/op-ghost/tenants/Apple-billing/applications", json={"name": "shop"}
    )
    assert response.status_code == 403


def test_application_list_rejects_outsider() -> None:
    """No grant in the tenant means no read of its applications."""
    client = _seeded()
    outsider = _tenant_client(client, "ghost")
    response = outsider.get("/v1/operator/op-1/tenants/Apple-billing/applications")
    assert response.status_code == 403


def test_application_create_links_credential() -> None:
    """Profiles name their provider token; unknown names fail fast."""
    client = _githubed(_seeded(), FakeGitHub())
    _credentialed(client)
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={"name": "shop", "credential": "github"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["credential"] == "github"
    ghost = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={"name": "ledger", "credential": "ghost"},
    )
    assert ghost.status_code == 400


def test_application_patch_updates_content_and_token() -> None:
    """Edits replace content per field; the token link updates or clears."""
    client = _githubed(_seeded(), FakeGitHub())
    _credentialed(client)
    _credentialed(client, "backup")
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={"name": "shop", "repos": ["shop"]},
    )
    assert created.status_code == 201, created.text
    updated = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop",
        json={"repos": ["shop", "ledger"], "credential": "backup", "status": "active"},
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["repos"] == ["shop", "ledger"]
    assert body["credential"] == "backup"
    assert body["status"] == "active"
    assert body["name"] == "shop"
    cleared = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop",
        json={"credential": ""},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["credential"] == ""


def test_application_orgs_round_trip() -> None:
    """The provider orgs record at create and update or clear on patch."""
    client = _githubed(_seeded(), FakeGitHub())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={"name": "shop", "orgs": ["acme-io", "acme-clone"]},
    )
    assert created.status_code == 201, created.text
    assert created.json()["orgs"] == ["acme-io", "acme-clone"]
    updated = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop",
        json={"orgs": ["acme-io"]},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["orgs"] == ["acme-io"]
    cleared = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop",
        json={"orgs": []},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["orgs"] == []


def test_application_patch_rejects_bad_status_and_ghost_token() -> None:
    """Status stays in vocabulary; links stay resolvable."""
    client = _githubed(_seeded(), FakeGitHub())
    _credentialed(client)
    client.post("/v1/operator/op-1/tenants/Apple-billing/applications", json={"name": "shop"})
    bad_status = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop",
        json={"status": "shipped"},
    )
    assert bad_status.status_code == 400
    ghost = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop",
        json={"credential": "ghost"},
    )
    assert ghost.status_code == 400
    missing = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/applications/ghost",
        json={"status": "active"},
    )
    assert missing.status_code == 404


def test_application_patch_member_is_forbidden() -> None:
    """Members read applications but never edit them."""
    client = _seeded()
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(client, "u-9")
    response = member.patch(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop",
        json={"status": "active"},
    )
    assert response.status_code == 403


def test_application_validate_expands_org() -> None:
    """org: entries resolve live; captured members verify, rest warn."""
    client = _githubed(
        _seeded(),
        FakeGitHub(orgs=("acme",), repos={"acme": ("acme/shop", "acme/new")}),
    )
    _credentialed(client)
    _captured(client, "acme/shop")
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={"name": "shop", "repos": ["org:acme"], "services": ["api"], "credential": "github"},
    )
    assert created.status_code == 201, created.text
    checked = client.post("/v1/operator/op-1/tenants/Apple-billing/applications/shop/validate")
    assert checked.status_code == 200, checked.text
    codes = {(row["severity"], row["code"]) for row in checked.json()}
    assert ("error", "unknown-repo") not in codes
    assert ("warning", "uncaptured-repo") in codes
    details = [row["detail"] for row in checked.json() if row["code"] == "uncaptured-repo"]
    assert details == ["repo visible but never captured: acme/new"]


def test_application_validate_accepts_url_and_scp_roots() -> None:
    """Full URLs and scp remotes compare as org/repo, never as typed."""
    client = _githubed(_seeded(), FakeGitHub())
    _credentialed(client)
    _captured(client, "acme/shop")
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={
            "name": "shop",
            "repos": ["https://github.com/acme/shop/", "git@github.com:acme/shop.git"],
            "services": ["api"],
        },
    )
    assert created.status_code == 201, created.text
    checked = client.post("/v1/operator/op-1/tenants/Apple-billing/applications/shop/validate")
    assert checked.status_code == 200, checked.text
    codes = {(row["severity"], row["code"]) for row in checked.json()}
    assert ("error", "unknown-repo") not in codes


def test_application_validate_flags_invented_repo() -> None:
    """Exact roots never captured fail closed at validation."""
    client = _githubed(_seeded(), FakeGitHub())
    _credentialed(client)
    client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={"name": "shop", "repos": ["nope"], "services": ["api"]},
    )
    checked = client.post("/v1/operator/op-1/tenants/Apple-billing/applications/shop/validate")
    assert checked.status_code == 200, checked.text
    codes = {(row["severity"], row["code"]) for row in checked.json()}
    assert ("error", "unknown-repo") in codes


def test_application_validate_needs_credential_for_org() -> None:
    """org: entries without a profile credential fail closed, never silently."""
    client = _githubed(_seeded(), FakeGitHub())
    client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={"name": "shop", "repos": ["org:acme"], "services": ["api"]},
    )
    checked = client.post("/v1/operator/op-1/tenants/Apple-billing/applications/shop/validate")
    assert checked.status_code == 200, checked.text
    codes = {(row["severity"], row["code"]) for row in checked.json()}
    assert ("error", "org-needs-credential") in codes


def test_application_validate_member_reads_findings() -> None:
    """Validation is read-only reporting, so members can run it."""
    client = _githubed(_seeded(), FakeGitHub())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications", json={"name": "shop"}
    )
    assert created.status_code == 201, created.text
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(client, "u-9")
    response = member.post("/v1/operator/op-1/tenants/Apple-billing/applications/shop/validate")
    assert response.status_code == 200, response.text
    assert isinstance(response.json(), list)
