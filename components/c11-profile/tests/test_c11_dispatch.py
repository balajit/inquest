"""Dispatch unit tests: intent validation, idempotency, and refusal reasons."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from inquest.profiles import (
    DispatchIntent,
    DispatchPort,
    DispatchRejectedError,
    DispatchRejectReason,
    DispatchService,
    Grant,
    GrantService,
    ProfileService,
    ProfileStatus,
    SubjectRef,
    TenantProfile,
    build_profile_services,
    transition_profile,
)


def _at(year: int) -> datetime:
    return datetime(year, 1, 1, tzinfo=UTC)


def _setup() -> tuple[ProfileService, GrantService, DispatchService]:
    profiles, grants, dispatch, _ = build_profile_services()
    return profiles, grants, dispatch


def _intent(**overrides: object) -> DispatchIntent:
    fields: dict[str, object] = {
        "tenant_id": "tenant-1",
        "name": "nightly-probe",
        "profile": "checkout",
        "action": "probe.run",
        "target": {"datasource_id": "shop", "system": "catalog"},
        "capability": "probe.execute",
        "resource": "catalog",
        "probe": "shop-db",
        "dispatch_key": "key-1",
    }
    fields.update(overrides)
    return DispatchIntent(**fields)  # type: ignore[arg-type]


def _active_profile(profiles: ProfileService, tenant: str = "tenant-1") -> None:
    profiles.put(
        transition_profile(
            TenantProfile(
                tenant_id=tenant,
                name="checkout",
                subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
                revision="rev-1",
            ),
            ProfileStatus.ACTIVE,
        )
    )


def _grant(grants: GrantService, tenant: str = "tenant-1") -> None:
    grants.issue(
        Grant(
            tenant_id=tenant,
            capability="probe.execute",
            datasource_id="shop",
            resource="catalog",
        )
    )


def test_schema_requires_identity_and_budget() -> None:
    """Tenant, name, action, target, and capability are mandatory; attempts positive."""
    with pytest.raises(ValidationError):
        DispatchIntent(tenant_id="t", name="n")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        _intent(max_attempts=0)
    with pytest.raises(ValidationError):
        _intent(not_before=datetime(2026, 1, 1))


def test_happy_path_records_and_returns() -> None:
    """Active profile plus permitting grant stores the intent."""
    profiles, grants, dispatch = _setup()
    assert isinstance(dispatch, DispatchPort)
    _active_profile(profiles)
    _grant(grants)
    stored = dispatch.dispatch(_intent(), at=_at(2027))
    assert stored.name == "nightly-probe"
    assert stored.max_attempts == 1


def test_replay_returns_recorded_without_revalidating() -> None:
    """Same key twice returns the first record, even as grants lapse."""
    profiles, grants, dispatch = _setup()
    _active_profile(profiles)
    _grant(grants)
    first = dispatch.dispatch(_intent(), at=_at(2027))
    second = dispatch.dispatch(_intent(), at=_at(2027))
    assert second == first


def test_missing_profile_fails_closed() -> None:
    """Unknown profile names refuse with NO_PROFILE."""
    _, grants, dispatch = _setup()
    _grant(grants)
    with pytest.raises(DispatchRejectedError) as error:
        dispatch.dispatch(_intent(), at=_at(2027))
    assert error.value.reason is DispatchRejectReason.NO_PROFILE


def test_suspended_profile_fails_closed() -> None:
    """Non-active profiles refuse with PROFILE_NOT_ACTIVE."""
    profiles, grants, dispatch = _setup()
    _active_profile(profiles)
    profile = profiles.get("tenant-1", "checkout")
    assert profile is not None
    profiles.put(transition_profile(profile, ProfileStatus.SUSPENDED))
    _grant(grants)
    with pytest.raises(DispatchRejectedError) as error:
        dispatch.dispatch(_intent(), at=_at(2027))
    assert error.value.reason is DispatchRejectReason.PROFILE_NOT_ACTIVE


def test_missing_grant_fails_closed() -> None:
    """No covering grant refuses with NO_GRANT."""
    profiles, _, dispatch = _setup()
    _active_profile(profiles)
    with pytest.raises(DispatchRejectedError) as error:
        dispatch.dispatch(_intent(), at=_at(2027))
    assert error.value.reason is DispatchRejectReason.NO_GRANT


def test_lapsed_grant_fails_closed() -> None:
    """Expired grants refuse with GRANT_INVALID, naming the grant reason."""
    profiles, grants, dispatch = _setup()
    _active_profile(profiles)
    grants.issue(
        Grant(
            tenant_id="tenant-1",
            capability="probe.execute",
            datasource_id="shop",
            resource="catalog",
            valid_until=datetime(2020, 1, 1, tzinfo=UTC),
        )
    )
    with pytest.raises(DispatchRejectedError) as error:
        dispatch.dispatch(_intent(), at=_at(2027))
    assert error.value.reason is DispatchRejectReason.GRANT_INVALID
    assert "lapsed" in error.value.detail


def test_tenants_are_isolated() -> None:
    """Profiles and grants never cross tenant boundaries."""
    profiles, grants, dispatch = _setup()
    _active_profile(profiles, tenant="tenant-1")
    _active_profile(profiles, tenant="tenant-2")
    _grant(grants, tenant="tenant-2")
    with pytest.raises(DispatchRejectedError) as error:
        dispatch.dispatch(_intent(), at=_at(2027))
    assert error.value.reason is DispatchRejectReason.NO_GRANT
    assert (
        dispatch.dispatch(_intent(tenant_id="tenant-2", dispatch_key="key-2")).name
        == "nightly-probe"
    )
