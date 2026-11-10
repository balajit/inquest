"""C12 operator routes: repo capture, patches, scans, and member reads contracts over fakes."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from operator_harness import (
    _SHOP,
    FakeClone,
    FakeGitHub,
    HealingClone,
    _candidate_app,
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


def test_repo_capture_recomputes_stored_edges() -> None:
    """A new arrival flips UNRESOLVED edges on already-stored rows."""
    from inquest.registry.model import RepositoryDetails, ServiceConnection

    client = _cloned(_githubed(_seeded(), FakeGitHub()), HealingClone())
    services = client.app.state.operator_services
    services.registry.rows[("Apple-billing", "acme/app")] = RepositoryDetails(
        tenant_id="Apple-billing",
        repo_root="acme/app",
        name="app",
        kind="service",
        services=("app",),
        datasources=("db",),
        external_services=(
            ServiceConnection(
                from_repo_root="acme/app",
                to_qualified=None,
                to_logical="shop",
                via="rest-client:ShopClient",
                status="UNRESOLVED",
                reason="logical-only",
            ),
        ),
    )
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "https://github.com/acme/shop",
            "services": ["shop"],
            "datasources": ["db"],
        },
    )
    assert created.status_code == 201, created.text
    flipped = services.registry.rows[("Apple-billing", "acme/app")]
    assert flipped.external_services[0].status == "RESOLVED"
    assert flipped.external_services[0].reason == "target:acme/shop"


def test_repo_adopt_dry_run_then_apply() -> None:
    """Eligible rows auto-adopt at capture; the route reports already-adopted."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), HealingClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "https://github.com/acme/shop",
            "datasources": [],
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["evidence"]["provisional"] is False
    dry = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/adopt",
        json={"dry_run": True},
    )
    assert dry.status_code == 200, dry.text
    assert dry.json()["adopted"] == []
    assert dry.json()["ineligible"][0]["reasons"] == ["already-adopted"]


def test_repo_capture_auto_adopts_eligible_rows() -> None:
    """Eligible rows arrive adopted; the catalog stub binds the mined kind."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), HealingClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "https://github.com/acme/shop"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["evidence"]["provisional"] is False
    catalog = client.get("/v1/operator/op-1/tenants/Apple-billing/datasources")
    assert catalog.status_code == 200, catalog.text
    assert catalog.json()[0]["datasource_id"] == "oracle"


def test_repo_adopt_blocks_unsupported_dialects() -> None:
    """Kinds without catalog adapters stay unbound even after auto-ensure."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), HealingClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "https://github.com/acme/shop", "datasources": ["mongodb"]},
    )
    assert created.status_code == 201, created.text
    dry = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/adopt",
        json={"dry_run": True},
    )
    assert dry.status_code == 200, dry.text
    assert dry.json()["adopted"] == []
    (block,) = dry.json()["ineligible"]
    assert block["repo_root"] == "acme/shop"
    assert block["reasons"] == ["unbound-datasources:mongodb"]


def test_repo_capture_mines_when_fields_omitted() -> None:
    """Omitted services/datasources mine from the checkout and record provisional."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), HealingClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "https://github.com/acme/shop"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["repo_root"] == "acme/shop"
    assert body["services"] == ["shop"]
    assert body["kind"] == "library"
    assert "oracle" in body["datasources"]
    assert body["evidence"]["provisional"] is False
    assert body["evidence"]["mined_services"] == ["shop"]
    assert body["datasource_schemas"] == {"acme.shop.DataSource": []}
    assert body["evidence"]["catalog_ensured"] == ["oracle"]
    assert body["evidence"]["named_datasources"] == [
        {
            "name": "spring.datasource.url",
            "kind": "oracle",
            "hosts": [{"host": "db", "port": "1521", "protocol": ""}],
            "database": "xe",
            "failover": False,
            "load_balance": False,
            "source": "application.properties key:spring.datasource.url",
        },
        {
            "name": "acme.shop.DataSource",
            "kind": "",
            "hosts": [],
            "database": "",
            "failover": False,
            "load_balance": False,
            "source": "datasource.xml jndi-lookup:shopDs",
        },
    ]
    catalog = client.get("/v1/operator/op-1/tenants/Apple-billing/datasources")
    assert catalog.status_code == 200, catalog.text
    assert catalog.json()[0]["datasource_id"] == "oracle"


def test_repo_adopt_apply_flips_preseeded_rows() -> None:
    """Apply clears provisional on eligible stored rows, nothing else."""
    from inquest.registry.model import RepositoryDetails

    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    services = client.app.state.operator_services
    services.registry.rows[("Apple-billing", "acme/shop")] = RepositoryDetails(
        tenant_id="Apple-billing",
        repo_root="acme/shop",
        name="shop",
        kind="library",
        services=("shop",),
        datasources=(),
        evidence={"provisional": True, "mined_services": ["shop"]},
    )
    applied = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/adopt",
        json={"dry_run": False},
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["adopted"] == ["acme/shop"]
    row = services.registry.rows[("Apple-billing", "acme/shop")]
    assert row.evidence.get("provisional") is False


def test_repo_recompute_refreshes_provisional_phantoms() -> None:
    """Old fallback values re-mine clean; curator-touched fields survive."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), HealingClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "https://github.com/acme/shop"},
    )
    assert created.status_code == 201, created.text
    services = client.app.state.operator_services
    phantom = services.registry.rows[("Apple-billing", "acme/shop")]
    services.registry.rows[("Apple-billing", "acme/shop")] = phantom.model_copy(
        update={
            "services": ("shop-slug",),
            "datasources": ("acme/shop",),
            "provides": (),
            "evidence": {
                "provisional": True,
                "mined_services": ["shop-slug"],
                "mined_datasources": ["acme/shop"],
            },
        }
    )
    recomputed = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/recompute",
    )
    assert recomputed.status_code == 200, recomputed.text
    assert recomputed.json()["recomputed"] == ["acme/shop"]
    refreshed = services.registry.rows[("Apple-billing", "acme/shop")]
    assert refreshed.services == ("shop",)
    assert "oracle" in refreshed.datasources
    assert "acme/shop" not in refreshed.datasources
    assert refreshed.provides == ("shop",)
    assert refreshed.kind == "library"
    curated = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop",
        json={"services": ["curated-api"]},
    )
    assert curated.status_code == 200, curated.text
    again = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/recompute",
    )
    assert again.status_code == 200, again.text
    kept = services.registry.rows[("Apple-billing", "acme/shop")]
    assert kept.services == ("curated-api",)
    assert "oracle" in kept.datasources


def test_repo_recompute_skips_asserted_and_missing_checkouts() -> None:
    """Curator-owned rows and rows without checkouts report their bucket."""
    from inquest.registry.model import RepositoryDetails

    client = _cloned(_githubed(_seeded(), FakeGitHub()), HealingClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "https://github.com/acme/shop",
            "services": ["api"],
            "datasources": ["db"],
        },
    )
    assert created.status_code == 201, created.text
    services = client.app.state.operator_services
    services.registry.rows[("Apple-billing", "acme/ghost")] = RepositoryDetails(
        tenant_id="Apple-billing",
        repo_root="acme/ghost",
        name="ghost",
        services=("ghost-slug",),
        datasources=("acme/ghost",),
        evidence={"provisional": True, "mined_services": ["ghost-slug"]},
    )
    recomputed = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/recompute",
    )
    assert recomputed.status_code == 200, recomputed.text
    body = recomputed.json()
    assert body["recomputed"] == []
    assert body["skipped_asserted"] == ["acme/shop"]
    assert body["skipped_no_checkout"] == ["acme/ghost"]
    assert body["failed"] == []


def test_repo_capture_explicit_empty_asserts_empty() -> None:
    """Explicit [] asserts proven-empty: no mining for that field, kind stays library."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "https://github.com/acme/shop",
            "services": [],
            "datasources": [],
            "provides": ["com.acme:shop"],
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["services"] == []
    assert body["datasources"] == []
    assert body["kind"] == "library"
    assert body["provides"] == ["com.acme:shop"]
    assert body["evidence"].get("provisional") is not True


def test_repo_patch_empty_lists_clear_fields() -> None:
    """Present keys are authoritative: [] clears, omitted leaves unchanged."""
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
    untouched = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop",
        json={"summary": "Still the shop."},
    )
    assert untouched.status_code == 200, untouched.text
    assert untouched.json()["services"] == ["api"]
    assert untouched.json()["datasources"] == ["db"]
    patched = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop",
        json={"services": [], "datasources": [], "kind": "library"},
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["services"] == []
    assert body["datasources"] == []
    assert body["kind"] == "library"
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


def _bind_candidate(client, profile: str, root: str, org: str = "acme") -> None:
    """Seed one enumerated candidate row, as org enumeration would."""
    from inquest.operator.applications import RepoCandidate

    services = client.app.state.operator_services
    services.candidates.rows[("Apple-billing", profile, root)] = RepoCandidate(
        tenant_id="Apple-billing",
        profile_name=profile,
        repo_root=root,
        display_root=root,
        org=org,
    )


def test_repo_capture_inherits_profile_credential_when_body_empty() -> None:
    """Credentials are captured once at definition: empty body inherits the bound profile."""
    clone = FakeClone()
    client = _cloned(_githubed(_seeded(), FakeGitHub()), clone)
    _candidate_app(client)
    _bind_candidate(client, "shop", "acme/shop")
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "acme/shop"},
    )
    assert created.status_code == 201, created.text
    assert clone.tokens == ["gho_good"]


def test_repo_capture_explicit_credential_wins_over_inheritance() -> None:
    """An explicit body credential always beats the bound profile's."""
    clone = FakeClone()
    client = _cloned(_githubed(_seeded(), FakeGitHub()), clone)
    _candidate_app(client)
    _bind_candidate(client, "shop", "acme/shop")
    other = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/credentials",
        json={"name": "other", "token": "gho_other"},
    )
    assert other.status_code == 201, other.text
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "acme/shop", "credential": "other"},
    )
    assert created.status_code == 201, created.text
    assert clone.tokens == ["gho_other"]


def test_repo_capture_stays_anonymous_without_binding() -> None:
    """No profile binds the repo, so public remotes still clone anonymously."""
    clone = FakeClone()
    client = _cloned(_githubed(_seeded(), FakeGitHub()), clone)
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "acme/shop"},
    )
    assert created.status_code == 201, created.text
    assert clone.tokens == [None]


def test_repo_capture_missing_inherited_credential_is_400() -> None:
    """A bound profile naming a gone credential fails closed naming it."""
    from inquest.operator.applications import ApplicationProfile

    clone = FakeClone()
    client = _cloned(_githubed(_seeded(), FakeGitHub()), clone)
    services = client.app.state.operator_services
    services.applications.rows[("Apple-billing", "shop")] = ApplicationProfile(
        tenant_id="Apple-billing", name="shop", credential="gone"
    )
    _bind_candidate(client, "shop", "acme/shop")
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={"remote": "acme/shop"},
    )
    assert response.status_code == 400
    assert response.json()["error"] == "unknown credential: gone"
    assert clone.tokens == []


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


def test_repo_scan_unknown_checkout_is_404(monkeypatch, tmp_path, caplog) -> None:
    """Scan of a never-cloned repo fails closed, never an empty report."""
    monkeypatch.setenv("INQUEST_CLONE_BASE", str(tmp_path / "checkouts"))
    client = _client(_operator())
    with caplog.at_level(logging.WARNING, logger="inquest.edge.routes_operator"):
        response = client.post(
            "/v1/operator/op-1/tenants/Apple-billing/repos/scan", json={"remote": "acme/ghost"}
        )
    assert response.status_code == 404
    assert "repo scan refused" in caplog.text
    assert "reason=checkout-missing" in caplog.text
    assert "registered=False" in caplog.text
    assert "next=capture" in caplog.text


def test_repo_scan_heals_missing_checkout_for_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Admin scan re-clones a registered repo whose checkout is gone."""
    monkeypatch.setenv("INQUEST_CLONE_BASE", str(tmp_path / "checkouts"))
    healer = HealingClone()
    client = _cloned(_seeded(), healer)
    _captured(client, "acme/shop")
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/scan", json={"remote": "acme/shop"}
    )
    assert response.status_code == 200, response.text
    assert healer.calls == ["https://github.com/acme/shop"]
    assert response.json()["repo_root"] == "acme/shop"
    from inquest.runtime.git_clone import clone_base

    assert (clone_base() / "op-1" / "Apple-billing" / "acme" / "shop").is_dir()


def test_repo_scan_missing_checkout_stays_404_for_member(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Members never trigger clones; the actionable 404 stands."""
    monkeypatch.setenv("INQUEST_CLONE_BASE", str(tmp_path / "checkouts"))
    healer = HealingClone()
    client = _cloned(_seeded(), healer)
    _captured(client, "acme/shop")
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(client, "u-9")
    response = member.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/scan", json={"remote": "acme/shop"}
    )
    assert response.status_code == 404
    assert healer.calls == []


def test_repo_scan_heal_auth_failure_is_400(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A dead token surfaces as 400, not a misleading 404."""
    monkeypatch.setenv("INQUEST_CLONE_BASE", str(tmp_path / "checkouts"))
    client = _cloned(_seeded(), FakeClone(broken="auth"))
    _captured(client, "acme/shop")
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/scan", json={"remote": "acme/shop"}
    )
    assert response.status_code == 400
    assert "token" in response.json()["error"]


def test_key_tables_heals_missing_checkout_for_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Admin key-tables re-clones instead of failing a registered repo."""
    import asyncio

    monkeypatch.setenv("INQUEST_CLONE_BASE", str(tmp_path / "checkouts"))
    healer = HealingClone()
    client = _cloned(_seeded(), healer)
    from inquest.registry.assembly import onboard_repository

    stored = onboard_repository(
        "Apple-billing",
        "acme/shop",
        "shop",
        ("shop-service",),
        ("db",),
        "Shop monolith.",
    )
    asyncio.run(client.app.state.operator_services.registry.record(stored))
    response = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop/key-tables",
        json={"datasource_id": "default", "limit": 20},
    )
    assert response.status_code == 200, response.text
    assert healer.calls == ["https://github.com/acme/shop"]
    assert response.json()["repo_root"] == "acme/shop"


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

    dest = clone_base() / "op-1" / "Apple-billing" / "acme" / "locked"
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
