"""Operator identity values. Tenants, users, memberships, and sessions.

The operator is the representative entity and owns one or more tenants.
Users act only through tenant memberships; standing derives from the
membership count, never stored. Sessions resolve exactly one tenant.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


class MembershipRole(StrEnum):
    """Closed role vocabulary. No other strings are valid."""

    MEMBER = "member"
    ADMIN = "admin"


class StandingStatus(StrEnum):
    """Closed standing vocabulary. Derived, never stored."""

    ACTIVE = "active"
    SUSPENDED = "suspended"


class AccessReason(StrEnum):
    """Closed denial vocabulary. Each gate fails with exactly one reason."""

    NO_SESSION = "no-session"
    NOT_A_MEMBER = "not-a-member"
    SUSPENDED = "suspended"
    TENANT_MISMATCH = "tenant-mismatch"
    OPERATOR_MISMATCH = "operator-mismatch"


class OperatorAccessError(ValueError):
    """Session or scope refusal. Carries the machine-readable reason."""

    def __init__(self, reason: AccessReason) -> None:
        super().__init__(f"operator access refused: {reason.value}")
        self.reason = reason


class SsoKind(StrEnum):
    """Closed SSO vocabulary. The kind selects issuer rules, never protocol."""

    ENTRA = "entra"
    GOOGLE = "google"
    GENERIC = "generic"


class Operator(BaseModel):
    """The representative entity. Owns tenants; acts through recorded sessions."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1, description="Stable operator identity.")
    display_name: str = Field(default="", description="Human-readable name.")
    contact: str = Field(default="", description="Operator contact channel.")
    tenant_prefix: str = Field(
        default="",
        description="Prefix stamped onto every tenant id this operator creates.",
    )
    sso_kind: SsoKind | None = Field(
        default=None, description="SSO provider kind; null means unconfigured."
    )
    sso_issuer: str = Field(default="", description="Provider issuer URL.")
    sso_client_id: str = Field(default="", description="Provider application id.")
    sso_tenant_hint: str = Field(default="", description="Entra tenant id or 'common'.")
    external_subject: str = Field(
        default="", description="Bound root subject; empty means no SSO root."
    )
    external_issuer: str = Field(
        default="", description="Which provider attested the root binding."
    )


class Tenant(BaseModel):
    """One group under the operator. Profiles and runs hang here."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Natural key, immutable.")
    operator_id: str = Field(min_length=1, description="Owning operator identity.")
    display_name: str = Field(default="", description="Human-readable name.")
    contact: str = Field(default="", description="Tenant channel; HITL fallback link.")
    status: str = Field(default="active", description="active or archived.")


class OperatorUser(BaseModel):
    """One human identity. Standing derives from memberships, never stored."""

    model_config = ConfigDict(frozen=True)

    user_id: str = Field(min_length=1, description="Stable user identity.")
    operator_id: str = Field(min_length=1, description="Owning operator identity.")
    display_name: str = Field(default="", description="Human-readable name.")
    contact: str = Field(default="", description="Human channel; HITL fallback link.")
    external_subject: str = Field(
        default="", description="Stable provider subject (e.g. Entra oid); empty when local-only."
    )
    external_issuer: str = Field(
        default="", description="Which provider attested it; empty when local-only."
    )


class Membership(BaseModel):
    """One user's standing in one tenant. Granted, never implicit (except operator)."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Target tenant.")
    user_id: str = Field(min_length=1, description="Member user.")
    is_admin: MembershipRole = Field(
        default=MembershipRole.MEMBER, description="Closed role vocabulary."
    )
    is_default: bool = Field(default=False, description="Exactly one per user.")
    granted_by: str = Field(min_length=1, description="Granting user id.")
    reason: str = Field(min_length=1, description="Why, required on every grant.")
    revoked_at: datetime | None = Field(
        default=None, description="UTC revocation time; None means active."
    )

    @field_validator("revoked_at")
    @classmethod
    def _require_utc(cls, value: datetime | None) -> datetime | None:
        """Naive timestamps fail closed; revocations are always UTC."""
        if value is not None and value.tzinfo is None:
            raise ValueError("revoked_at must carry timezone info")
        return value


class UserStanding(BaseModel):
    """Derived standing. Computed from non-revoked memberships, never stored."""

    model_config = ConfigDict(frozen=True)

    user_id: str = Field(min_length=1, description="Subject user.")
    memberships: int = Field(ge=0, description="Current non-revoked membership count.")
    status: StandingStatus = Field(description="active when memberships > 0 else suspended.")


class ProfileChange(BaseModel):
    """One append-only change record. Inserts only; updates never happen."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    profile_name: str = Field(min_length=1, description="Changed profile.")
    field: str = Field(min_length=1, description="What changed.")
    old_digest: str = Field(default="", description="Digest before, never content.")
    new_digest: str = Field(default="", description="Digest after, never content.")
    operator_record_id: str = Field(default="", description="Authorizing record.")
    actor: str = Field(default="", description="Deciding user id.")


class SessionContext(BaseModel):
    """One resolved session. Immutable; switching tenants is a new session."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Session tenant, resolved once.")
    user_id: str = Field(min_length=1, description="Acting user.")
    is_default_tenant: bool = Field(default=False, description="True when tenant is the default.")


def derive_standing(user_id: str, memberships: tuple[Membership, ...]) -> UserStanding:
    """Standing from live rows. Revoked rows count for audit, never for access."""
    live = [item for item in memberships if item.revoked_at is None]
    return UserStanding(
        user_id=user_id,
        memberships=len(live),
        status=StandingStatus.ACTIVE if live else StandingStatus.SUSPENDED,
    )


@traced("operator.session.resolve")
@timed("operator.session.resolve")
def resolve_session(
    tenant_id: str, user_id: str, memberships: tuple[Membership, ...]
) -> SessionContext:
    """Resolve one session or fail closed. No tenant means no session."""
    if not tenant_id:
        raise OperatorAccessError(AccessReason.NO_SESSION)
    if not user_id:
        raise OperatorAccessError(AccessReason.NO_SESSION)
    live = [item for item in memberships if item.tenant_id == tenant_id and item.revoked_at is None]
    if not live:
        standing = derive_standing(user_id, memberships)
        if standing.status is StandingStatus.SUSPENDED:
            raise OperatorAccessError(AccessReason.SUSPENDED)
        raise OperatorAccessError(AccessReason.NOT_A_MEMBER)
    defaults = [item for item in memberships if item.is_default and item.revoked_at is None]
    return SessionContext(
        tenant_id=tenant_id,
        user_id=user_id,
        is_default_tenant=bool(defaults and defaults[0].tenant_id == tenant_id),
    )


def check_row_tenant(session: SessionContext, row_tenant_id: str) -> None:
    """Enforce row-level tenant match. Smuggled ids fail closed here."""
    if row_tenant_id != session.tenant_id:
        raise OperatorAccessError(AccessReason.TENANT_MISMATCH)


@traced("operator.grant.authorize")
@timed("operator.grant.authorize")
def authorize_grant(
    granter_id: str,
    target_tenant_id: str,
    granter_memberships: tuple[Membership, ...],
    operator_id: str,
) -> None:
    """Allow a membership grant or fail closed with the reason.

    The operator root (granter id equals the operator id) may grant in any
    tenant; every root act is recorded with target tenant and reason by the
    caller. Anyone else needs a live admin membership in the target tenant:
    admin power never crosses tenants. Suspended granters fail as suspended.
    """
    if not granter_id:
        raise OperatorAccessError(AccessReason.NO_SESSION)
    if granter_id == operator_id:
        return
    live_admin = [
        item
        for item in granter_memberships
        if item.tenant_id == target_tenant_id
        and item.revoked_at is None
        and item.is_admin is MembershipRole.ADMIN
    ]
    if live_admin:
        return
    standing = derive_standing(granter_id, granter_memberships)
    if standing.status is StandingStatus.SUSPENDED:
        raise OperatorAccessError(AccessReason.SUSPENDED)
    raise OperatorAccessError(AccessReason.NOT_A_MEMBER)


__all__ = [
    "AccessReason",
    "Membership",
    "MembershipRole",
    "Operator",
    "OperatorAccessError",
    "OperatorUser",
    "ProfileChange",
    "SessionContext",
    "StandingStatus",
    "Tenant",
    "UserStanding",
    "authorize_grant",
    "check_row_tenant",
    "derive_standing",
    "resolve_session",
]
