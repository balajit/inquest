"""Profile port fakes for consumer tests. Delegating, never diverging."""

from __future__ import annotations

from collections.abc import Callable

from inquest.profiles.model import ProfilePort, ProfileService, TenantProfile


class PresetProfiles:
    """ProfilePort fake preloaded with profiles. Storage delegates to the service."""

    def __init__(self, *profiles: TenantProfile) -> None:
        self._service = ProfileService()
        for profile in profiles:
            self._service.put(profile)

    def get(self, tenant_id: str, name: str) -> TenantProfile | None:
        """Return the stored profile, or None when absent."""
        return self._service.get(tenant_id, name)

    def list_for_tenant(self, tenant_id: str) -> list[TenantProfile]:
        """All profiles for one tenant, in name order."""
        return self._service.list_for_tenant(tenant_id)

    def put(self, profile: TenantProfile) -> TenantProfile:
        """Upsert, enforcing lifecycle exactly like the service."""
        return self._service.put(profile)


def assert_profile_port_contract(make: Callable[[], ProfilePort]) -> None:
    """Shared ProfilePort shape: missing reads empty, upserts round-trip."""
    from inquest.profiles.model import ProfileStatus, SubjectRef, TenantProfile

    port = make()
    assert port.get("t", "missing") is None
    assert port.list_for_tenant("t") == []
    stored = port.put(
        TenantProfile(
            tenant_id="t",
            name="checkout",
            subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
            revision="rev-1",
        )
    )
    assert port.get("t", "checkout") == stored
    assert port.get("t", "checkout") is not None
    assert stored.status is ProfileStatus.DRAFT
    assert [p.name for p in port.list_for_tenant("t")] == ["checkout"]
    assert port.list_for_tenant("other") == []


__all__ = ["PresetProfiles", "assert_profile_port_contract"]
