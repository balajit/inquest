"""Advisory port fakes for consumer tests. Delegating, never diverging."""

from __future__ import annotations

from collections.abc import Callable

from inquest.profiles.advisory import AdvisoryInput, AdvisoryPort
from inquest.profiles.model import ProfileService


class PresetAdvisories:
    """AdvisoryPort fake over a caller-supplied profile service."""

    def __init__(self, profiles: ProfileService, *advisories: AdvisoryInput) -> None:
        from inquest.profiles.advisory import AdvisoryService

        self._service = AdvisoryService(profiles)
        for advisory in advisories:
            self._service.attach(advisory)

    def attach(self, advisory: AdvisoryInput) -> AdvisoryInput:
        """Attach one advisory, validating like the service."""
        return self._service.attach(advisory)

    def list_for(self, tenant_id: str, profile: str) -> list[AdvisoryInput]:
        """Attached advisories in insertion order."""
        return self._service.list_for(tenant_id, profile)


def assert_advisory_port_contract(
    make: Callable[[], tuple[AdvisoryPort, str, str]],
) -> None:
    """Shared AdvisoryPort shape: missing reads empty, attaches round-trip in order."""
    from inquest.profiles.advisory import AdvisoryInput, AdvisoryKind

    port, tenant_id, profile = make()
    assert port.list_for(tenant_id, profile) == []
    first = port.attach(
        AdvisoryInput(tenant_id=tenant_id, profile=profile, kind=AdvisoryKind.NOTE, title="a")
    )
    second = port.attach(
        AdvisoryInput(tenant_id=tenant_id, profile=profile, kind=AdvisoryKind.CAUTION, title="b")
    )
    assert port.list_for(tenant_id, profile) == [first, second]


__all__ = ["PresetAdvisories", "assert_advisory_port_contract"]
