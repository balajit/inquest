"""Port contract tests: every implementation satisfies the shared shape."""

from __future__ import annotations

from inquest.profiles import (
    DispatchIntent,
    DispatchTarget,
    Grant,
    GrantService,
    ProbeStatus,
    ProfileService,
    ProfileStatus,
    SubjectRef,
    TenantProfile,
    build_profile_services,
    transition_profile,
)
from inquest.profiles.advisory import AdvisoryService
from tests.doubles import (
    AllowAllGrants,
    DenyAllGrants,
    PresetAdvisories,
    PresetProfiles,
    RecordingDispatch,
    ScriptedProbePort,
    assert_advisory_port_contract,
    assert_dispatch_port_contract,
    assert_grant_port_contract,
    assert_probe_port_contract,
    assert_profile_port_contract,
)


def _checkout_draft(tenant_id: str = "t") -> TenantProfile:
    return TenantProfile(
        tenant_id=tenant_id,
        name="checkout",
        subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
        revision="rev-1",
    )


def _active_profiles(tenant_id: str = "t") -> ProfileService:
    profiles = ProfileService()
    profiles.put(transition_profile(_checkout_draft(tenant_id), ProfileStatus.ACTIVE))
    return profiles


def test_profile_port_contract() -> None:
    """Service and preset fake share storage semantics."""
    assert_profile_port_contract(ProfileService)
    assert_profile_port_contract(lambda: PresetProfiles())


def test_grant_port_contract() -> None:
    """Service and both fakes answer checks with typed verdicts."""
    assert_grant_port_contract(GrantService)
    assert_grant_port_contract(AllowAllGrants)
    assert_grant_port_contract(DenyAllGrants)


def test_probe_port_contract() -> None:
    """The scripted fake honors its script and marks the rest unknown."""
    assert_probe_port_contract(
        lambda: (ScriptedProbePort({"shop-db": ProbeStatus.PASS}), "shop-db")
    )


def test_dispatch_port_contract() -> None:
    """Service and recording fake echo dispatches and replay idempotently."""
    profiles, grants, service, _ = build_profile_services()
    profiles.put(transition_profile(_checkout_draft(), ProfileStatus.ACTIVE))
    grants.issue(
        Grant(tenant_id="t", capability="probe.run", datasource_id="shop", resource="catalog")
    )
    intent = DispatchIntent(
        tenant_id="t",
        name="nightly",
        profile="checkout",
        action="probe.run",
        target=DispatchTarget(datasource_id="shop", system="catalog"),
        capability="probe.run",
        resource="catalog",
        dispatch_key="k-1",
    )
    assert_dispatch_port_contract(lambda: (service, intent))
    assert_dispatch_port_contract(lambda: (RecordingDispatch(), intent))


def test_advisory_port_contract() -> None:
    """Service and preset fake attach and list in order."""
    assert_advisory_port_contract(lambda: (AdvisoryService(_active_profiles()), "t", "checkout"))
    assert_advisory_port_contract(lambda: (PresetAdvisories(_active_profiles()), "t", "checkout"))
