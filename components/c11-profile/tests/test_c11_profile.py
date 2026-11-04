"""Profile unit tests: schema, lifecycle, and the in-memory port."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from inquest.profiles import (
    ProfilePort,
    ProfileService,
    ProfileStatus,
    ProfileTransitionError,
    SubjectRef,
    TenantProfile,
    build_profile_services,
    transition_profile,
)


def _profile(**overrides: object) -> TenantProfile:
    fields: dict[str, object] = {
        "tenant_id": "tenant-1",
        "name": "checkout",
        "subjects": (SubjectRef(datasource_id="shop", system="catalog"),),
        "revision": "rev-1",
    }
    fields.update(overrides)
    return TenantProfile(**fields)  # type: ignore[arg-type]


def test_schema_requires_identity() -> None:
    """Tenant and name are mandatory; models are frozen."""
    with pytest.raises(ValidationError):
        TenantProfile(name="x", revision="r")  # type: ignore[call-arg]
    profile = _profile()
    with pytest.raises(ValidationError):
        profile.tenant_id = "other"


def test_legal_transitions() -> None:
    """Every documented edge moves forward and keeps the payload."""
    draft = _profile()
    active = transition_profile(draft, ProfileStatus.ACTIVE)
    assert active.status is ProfileStatus.ACTIVE
    assert active.tenant_id == draft.tenant_id and active.subjects == draft.subjects
    assert transition_profile(active, ProfileStatus.SUSPENDED).status is ProfileStatus.SUSPENDED
    assert transition_profile(active, ProfileStatus.ARCHIVED).status is ProfileStatus.ARCHIVED
    suspended = transition_profile(active, ProfileStatus.SUSPENDED)
    assert transition_profile(suspended, ProfileStatus.ACTIVE).status is ProfileStatus.ACTIVE
    assert transition_profile(draft, ProfileStatus.ARCHIVED).status is ProfileStatus.ARCHIVED


def test_illegal_transitions_fail_closed() -> None:
    """Backward moves, self loops, and exits from terminal state raise."""
    draft = _profile()
    for target in (ProfileStatus.DRAFT, ProfileStatus.SUSPENDED):
        with pytest.raises(ProfileTransitionError):
            transition_profile(draft, target)
    active = transition_profile(draft, ProfileStatus.ACTIVE)
    with pytest.raises(ProfileTransitionError):
        transition_profile(active, ProfileStatus.DRAFT)
    archived = transition_profile(active, ProfileStatus.ARCHIVED)
    for target in ProfileStatus:
        with pytest.raises(ProfileTransitionError):
            transition_profile(archived, target)
    try:
        transition_profile(archived, ProfileStatus.ACTIVE)
    except ProfileTransitionError as error:
        assert error.from_status is ProfileStatus.ARCHIVED
        assert error.to_status is ProfileStatus.ACTIVE


def test_service_implements_port() -> None:
    """The builder exposes profiles as a port with round-trip storage."""
    service, _, _, _ = build_profile_services()
    assert isinstance(service, ProfilePort)
    assert service.get("tenant-1", "missing") is None
    stored = service.put(_profile())
    assert service.get("tenant-1", "checkout") == stored


def test_put_enforces_lifecycle() -> None:
    """Identical rewrites pass; illegal moves raise; field edits pass."""
    service = ProfileService()
    service.put(_profile())
    assert service.put(_profile()) is not None
    with pytest.raises(ProfileTransitionError):
        service.put(_profile(status=ProfileStatus.SUSPENDED))
    edited = _profile(exclusions=("legacy",))
    assert service.put(edited).exclusions == ("legacy",)
    assert service.put(_profile(status=ProfileStatus.ACTIVE)).status is ProfileStatus.ACTIVE


def test_tenants_are_isolated_by_key() -> None:
    """Same name under another tenant is a different profile."""
    service = ProfileService()
    service.put(_profile())
    service.put(_profile(tenant_id="tenant-2"))
    assert service.get("tenant-1", "checkout") is not None
    assert service.get("tenant-2", "checkout") is not None
    assert service.get("tenant-1", "checkout") != service.get("tenant-2", "checkout")
