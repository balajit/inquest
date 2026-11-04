"""Grant port fakes for consumer tests. Deterministic, no I/O, no clock reads."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from inquest.profiles.grants import Grant, GrantPort, GrantReason, GrantVerdict


class AllowAllGrants:
    """GrantPort fake that permits everything, recording each check."""

    def __init__(self) -> None:
        self.issued: list[Grant] = []
        self.checked: list[tuple[str, str, str, str]] = []

    def issue(self, grant: Grant) -> Grant:
        """Record one grant. Returns it as stored."""
        self.issued.append(grant)
        return grant

    def check(
        self,
        tenant_id: str,
        capability: str,
        datasource_id: str,
        resource: str,
        requested_rows: int | None = None,
        at: datetime | None = None,
    ) -> GrantVerdict:
        """Always allow. Records the request key for assertions."""
        _ = (requested_rows, at)
        self.checked.append((tenant_id, capability, datasource_id, resource))
        return GrantVerdict(allow=True, reason=GrantReason.ALLOWED, detail="fake permits")


class DenyAllGrants:
    """GrantPort fake that refuses everything with NO_MATCH."""

    def __init__(self) -> None:
        self.issued: list[Grant] = []
        self.checked: list[tuple[str, str, str, str]] = []

    def issue(self, grant: Grant) -> Grant:
        """Record one grant. Checks still refuse."""
        self.issued.append(grant)
        return grant

    def check(
        self,
        tenant_id: str,
        capability: str,
        datasource_id: str,
        resource: str,
        requested_rows: int | None = None,
        at: datetime | None = None,
    ) -> GrantVerdict:
        """Always refuse with NO_MATCH. Records the request key for assertions."""
        _ = (requested_rows, at)
        self.checked.append((tenant_id, capability, datasource_id, resource))
        return GrantVerdict(allow=False, reason=GrantReason.NO_MATCH, detail="fake refuses")


def assert_grant_port_contract(make: Callable[[], GrantPort]) -> None:
    """Shared GrantPort shape: issue echoes, check answers with a verdict."""
    port = make()
    grant = Grant(tenant_id="t", capability="code.read", datasource_id="shop", resource="*")
    assert port.issue(grant) == grant
    verdict = port.check("t", "code.read", "shop", "product")
    assert isinstance(verdict, GrantVerdict)
    assert isinstance(verdict.allow, bool)


__all__ = ["AllowAllGrants", "DenyAllGrants", "assert_grant_port_contract"]
