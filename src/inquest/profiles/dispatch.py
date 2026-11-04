"""Dispatch intents. Validated desires to run, never the running itself.

A dispatch intent records what should run, where, and under which grant:
an action against a target system, gated on an active tenant profile and a
currently permitting grant. Validation happens once, at dispatch time, using
the profile and grant services wired into the dispatch service.

Execution state lives with orchestration, not here: intents carry no status
and never transition. Re-dispatching an idempotency key replays the recorded
intent without revalidating, so retries are safe even as grants lapse.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.grants import GrantReason, GrantService
from inquest.profiles.model import ProfileService, ProfileStatus

logger = get_logger(__name__)


class DispatchRejectReason(StrEnum):
    """Closed refusal vocabulary. Every refusal names its missing precondition."""

    NO_PROFILE = "no_profile"
    PROFILE_NOT_ACTIVE = "profile_not_active"
    NO_GRANT = "no_grant"
    GRANT_INVALID = "grant_invalid"


class DispatchRejectedError(ValueError):
    """Dispatch refused. Carries the machine-readable reason."""

    def __init__(self, reason: DispatchRejectReason, detail: str = "") -> None:
        super().__init__(f"dispatch refused: {reason.value}" + (f": {detail}" if detail else ""))
        self.reason = reason
        self.detail = detail


class DispatchTarget(BaseModel):
    """Where the action runs. Concrete identity, no content hash."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, description="Owning datasource.")
    system: str = Field(min_length=1, description="Target system within the datasource.")


class DispatchIntent(BaseModel):
    """One validated desire to run. Frozen; orchestration owns what happens next."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant.")
    name: str = Field(min_length=1, description="Intent name, unique per tenant.")
    profile: str = Field(min_length=1, description="Active profile name this runs under.")
    action: str = Field(min_length=1, description="Dotted action, e.g. probe.run.")
    target: DispatchTarget = Field(description="System the action runs against.")
    capability: str = Field(min_length=1, description="Grant capability the run needs.")
    resource: str = Field(min_length=1, description="Grant resource the run needs.")
    probe: str | None = Field(default=None, description="Probe definition name, if any.")
    not_before: datetime | None = Field(default=None, description="Earliest start, UTC.")
    max_attempts: int = Field(default=1, ge=1, description="Attempt budget for orchestration.")
    dispatch_key: str = Field(min_length=1, description="Replay key; repeats return recorded.")

    @field_validator("not_before")
    @classmethod
    def _require_utc(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("not_before must carry timezone info")
        return value


def _utcnow() -> datetime:
    return datetime.now(UTC)


@runtime_checkable
class DispatchPort(Protocol):
    """Intent intake with validation. Storage is keyed, replay is free."""

    def dispatch(self, intent: DispatchIntent, at: datetime | None = None) -> DispatchIntent:
        """Validate and record one intent. Known keys replay without revalidating."""
        ...


class DispatchService:
    """Dispatch port implementation. Validates against profiles and grants."""

    def __init__(self, profiles: ProfileService, grants: GrantService) -> None:
        self._profiles = profiles
        self._grants = grants
        self._intents: dict[tuple[str, str], DispatchIntent] = {}

    @traced("profiles.dispatch")
    @timed("profiles.dispatch")
    def dispatch(self, intent: DispatchIntent, at: datetime | None = None) -> DispatchIntent:
        """Validate profile and grant, then record. Replays are returned as-is."""
        logger.debug(
            "dispatch requested tenant_id=%s dispatch_key=%s action=%s capability=%s",
            intent.tenant_id,
            intent.dispatch_key,
            intent.action,
            intent.capability,
        )
        key = (intent.tenant_id, intent.dispatch_key)
        recorded = self._intents.get(key)
        if recorded is not None:
            logger.info(
                "dispatch replayed tenant_id=%s dispatch_key=%s",
                intent.tenant_id,
                intent.dispatch_key,
            )
            return recorded
        moment = at or _utcnow()
        profile = self._profiles.get(intent.tenant_id, intent.profile)
        if profile is None:
            logger.warning(
                "dispatch rejected tenant_id=%s dispatch_key=%s reason=no_profile profile=%s",
                intent.tenant_id,
                intent.dispatch_key,
                intent.profile,
            )
            raise DispatchRejectedError(
                DispatchRejectReason.NO_PROFILE,
                f"no profile {intent.profile!r} for tenant {intent.tenant_id!r}",
            )
        if profile.status is not ProfileStatus.ACTIVE:
            logger.warning(
                "dispatch rejected tenant_id=%s dispatch_key=%s "
                "reason=profile_not_active status=%s",
                intent.tenant_id,
                intent.dispatch_key,
                profile.status.value,
            )
            raise DispatchRejectedError(
                DispatchRejectReason.PROFILE_NOT_ACTIVE,
                f"profile {intent.profile!r} is {profile.status.value}",
            )
        verdict = self._grants.check(
            intent.tenant_id,
            intent.capability,
            intent.target.datasource_id,
            intent.resource,
            at=moment,
        )
        if not verdict.allow:
            reason = (
                DispatchRejectReason.NO_GRANT
                if verdict.reason is GrantReason.NO_MATCH
                else DispatchRejectReason.GRANT_INVALID
            )
            logger.warning(
                "dispatch rejected tenant_id=%s dispatch_key=%s reason=%s grant_reason=%s",
                intent.tenant_id,
                intent.dispatch_key,
                reason.value,
                verdict.reason.value,
            )
            raise DispatchRejectedError(reason, verdict.detail)
        self._intents[key] = intent
        logger.info(
            "dispatch recorded tenant_id=%s dispatch_key=%s action=%s",
            intent.tenant_id,
            intent.dispatch_key,
            intent.action,
        )
        return intent


__all__ = [
    "DispatchIntent",
    "DispatchPort",
    "DispatchRejectReason",
    "DispatchRejectedError",
    "DispatchService",
    "DispatchTarget",
]
