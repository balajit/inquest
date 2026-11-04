"""Advisory unit tests: shapes, attachment, and unknown-profile refusal."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from inquest.profiles import (
    AdvisoryInput,
    AdvisoryKind,
    AdvisoryPort,
    AdvisoryRejectedError,
    AdvisoryRejectReason,
    ProfileStatus,
    SubjectRef,
    TenantProfile,
    build_profile_services,
    transition_profile,
)


def _profile(tenant: str = "tenant-1") -> TenantProfile:
    return TenantProfile(
        tenant_id=tenant,
        name="checkout",
        subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
        revision="rev-1",
    )


def _advisory(**overrides: object) -> AdvisoryInput:
    fields: dict[str, object] = {
        "tenant_id": "tenant-1",
        "profile": "checkout",
        "kind": AdvisoryKind.NOTE,
        "title": "Holiday freeze",
        "body": "Deploys pause in December.",
    }
    fields.update(overrides)
    return AdvisoryInput(**fields)  # type: ignore[arg-type]


def test_schema_requires_identity_and_kind() -> None:
    """Tenant, profile, kind, and title are mandatory."""
    with pytest.raises(ValidationError):
        AdvisoryInput(tenant_id="t", profile="p", kind=AdvisoryKind.NOTE)  # type: ignore[call-arg]


def test_attach_and_list_round_trip_in_order() -> None:
    """Attached advisories list back in insertion order."""
    profiles, _, _, advisory = build_profile_services()
    assert isinstance(advisory, AdvisoryPort)
    profiles.put(transition_profile(_profile(), ProfileStatus.ACTIVE))
    first = advisory.attach(_advisory(title="First"))
    second = advisory.attach(_advisory(title="Second", kind=AdvisoryKind.CAUTION))
    assert advisory.list_for("tenant-1", "checkout") == [first, second]
    assert advisory.list_for("tenant-1", "other") == []


def test_unknown_profile_refuses() -> None:
    """Orphaned notes refuse with NO_PROFILE rather than storing silently."""
    _, _, _, advisory = build_profile_services()
    with pytest.raises(AdvisoryRejectedError) as error:
        advisory.attach(_advisory())
    assert error.value.reason is AdvisoryRejectReason.NO_PROFILE


def test_draft_profiles_accept_notes() -> None:
    """Onboarding drafts collect advisories before activation."""
    profiles, _, _, advisory = build_profile_services()
    profiles.put(_profile())
    assert advisory.attach(_advisory()).profile == "checkout"


def test_tenants_are_isolated() -> None:
    """Same profile name under another tenant holds separate advisories."""
    profiles, _, _, advisory = build_profile_services()
    profiles.put(_profile())
    profiles.put(_profile(tenant="tenant-2"))
    advisory.attach(_advisory())
    advisory.attach(_advisory(tenant_id="tenant-2"))
    assert len(advisory.list_for("tenant-1", "checkout")) == 1
    assert len(advisory.list_for("tenant-2", "checkout")) == 1
