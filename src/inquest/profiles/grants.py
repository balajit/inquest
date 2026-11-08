"""Grant value types. Capability grants with fail-closed checks.

A grant names what one tenant may do: a capability on a datasource resource,
optionally bounded by row limits and a validity window. Checks are pure
functions of the request, the grant set, and an explicit timestamp;
default-deny means anything unmatched, expired, or over limit refuses with a
typed reason rather than an exception. Revocation lives with persistence;
here grants lapse only through their validity window.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


class GrantReason(StrEnum):
    """Closed check vocabulary. Absence of a grant is a reason, not an error."""

    ALLOWED = "allowed"
    NO_MATCH = "no_match"
    EXPIRED = "expired"
    OVER_LIMIT = "over_limit"


class GrantLimits(BaseModel):
    """Optional bounds on a grant. Unset means unbounded."""

    model_config = ConfigDict(frozen=True)

    max_rows: int | None = Field(default=None, ge=1, description="Row ceiling, if any.")


class Grant(BaseModel):
    """One capability grant. Frozen; capability strings use dotted convention."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant.")
    capability: str = Field(min_length=1, description="Dotted capability, e.g. code.read.")
    datasource_id: str = Field(min_length=1, description="Datasource the grant covers.")
    resource: str = Field(
        default="*", min_length=1, description="Resource name, or * for all resources."
    )
    limits: GrantLimits = Field(default_factory=GrantLimits)
    valid_from: datetime | None = Field(default=None, description="Inclusive start, UTC.")
    valid_until: datetime | None = Field(default=None, description="Exclusive end, UTC.")

    @field_validator("valid_from", "valid_until")
    @classmethod
    def _require_utc(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("grant validity bounds must carry timezone info")
        return value


class GrantVerdict(BaseModel):
    """One check outcome. allow is False unless a grant explicitly permits."""

    model_config = ConfigDict(frozen=True)

    allow: bool = Field(description="True only on an explicit permitting grant.")
    reason: GrantReason = Field(description="Typed reason for the outcome.")
    detail: str = Field(default="", description="Human-readable explanation.")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _covers(grant: Grant, datasource_id: str, resource: str) -> bool:
    """Scope match: datasource and resource, case-insensitively, or wildcard.

    Catalog matching folds case, so grants must too — otherwise a grant for
    BILLING.ORDERS would never admit billing.orders.
    """
    return (
        grant.datasource_id.casefold() == datasource_id.casefold()
        and grant.resource.casefold()
        in (
            "*",
            resource.casefold(),
        )
    )


@traced("profiles.check_grants")
@timed("profiles.check_grants")
def check_grants(
    grants: list[Grant],
    tenant_id: str,
    capability: str,
    datasource_id: str,
    resource: str,
    requested_rows: int | None = None,
    at: datetime | None = None,
) -> GrantVerdict:
    """Check a request against grants. Pure; default-deny on every miss.

    First permitting grant wins; otherwise the most specific refusal wins:
    expired beats over-limit beats no-match, so callers learn the sharpest
    reason without probing further.
    """
    logger.debug(
        "grant check requested tenant_id=%s capability=%s "
        "datasource_id=%s resource=%s grant_count=%d",
        tenant_id,
        capability,
        datasource_id,
        resource,
        len(grants),
    )
    moment = at or _utcnow()
    expired: GrantVerdict | None = None
    over_limit: GrantVerdict | None = None
    for grant in grants:
        if grant.tenant_id != tenant_id or grant.capability != capability:
            continue
        if not _covers(grant, datasource_id, resource):
            continue
        if grant.valid_from is not None and moment < grant.valid_from:
            expired = expired or GrantVerdict(
                allow=False,
                reason=GrantReason.EXPIRED,
                detail=f"grant not yet valid (from {grant.valid_from.isoformat()})",
            )
            continue
        if grant.valid_until is not None and moment >= grant.valid_until:
            expired = expired or GrantVerdict(
                allow=False,
                reason=GrantReason.EXPIRED,
                detail=f"grant lapsed (until {grant.valid_until.isoformat()})",
            )
            continue
        if (
            requested_rows is not None
            and grant.limits.max_rows is not None
            and requested_rows > grant.limits.max_rows
        ):
            over_limit = over_limit or GrantVerdict(
                allow=False,
                reason=GrantReason.OVER_LIMIT,
                detail=f"requested {requested_rows} rows exceeds limit {grant.limits.max_rows}",
            )
            continue
        return GrantVerdict(allow=True, reason=GrantReason.ALLOWED, detail="grant permits")
    if expired is not None:
        return expired
    if over_limit is not None:
        return over_limit
    return GrantVerdict(
        allow=False,
        reason=GrantReason.NO_MATCH,
        detail=f"no grant for {capability} on {datasource_id}.{resource}",
    )


@runtime_checkable
class GrantPort(Protocol):
    """Capability grant store with fail-closed checks."""

    def issue(self, grant: Grant) -> Grant:
        """Record one grant. Returns it as stored."""
        ...

    def check(
        self,
        tenant_id: str,
        capability: str,
        datasource_id: str,
        resource: str,
        requested_rows: int | None = None,
        at: datetime | None = None,
    ) -> GrantVerdict:
        """Check a request. Pure apart from the clock default."""
        ...


class GrantService:
    """Grant port implementation. In-memory list; revocation lives downstream."""

    def __init__(self) -> None:
        self._grants: list[Grant] = []

    @traced("profiles.grants.issue")
    @timed("profiles.grants.issue")
    def issue(self, grant: Grant) -> Grant:
        """Record one grant. Returns it as stored."""
        logger.debug(
            "grant save requested tenant_id=%s capability=%s datasource_id=%s resource=%s",
            grant.tenant_id,
            grant.capability,
            grant.datasource_id,
            grant.resource,
        )
        self._grants.append(grant)
        logger.info(
            "grant issued tenant_id=%s capability=%s datasource_id=%s resource=%s",
            grant.tenant_id,
            grant.capability,
            grant.datasource_id,
            grant.resource,
        )
        return grant

    @traced("profiles.grants.check")
    @timed("profiles.grants.check")
    def check(
        self,
        tenant_id: str,
        capability: str,
        datasource_id: str,
        resource: str,
        requested_rows: int | None = None,
        at: datetime | None = None,
    ) -> GrantVerdict:
        """Check a request against recorded grants. Default-deny."""
        verdict = check_grants(
            self._grants, tenant_id, capability, datasource_id, resource, requested_rows, at
        )
        if not verdict.allow:
            logger.info(
                "grant check refused tenant_id=%s capability=%s resource=%s reason=%s",
                tenant_id,
                capability,
                resource,
                verdict.reason.value,
            )
        return verdict


__all__ = [
    "Grant",
    "GrantLimits",
    "GrantPort",
    "GrantReason",
    "GrantService",
    "GrantVerdict",
    "check_grants",
]
