"""Advisory inputs. Reference material attached to profiles.

Advisories orient reasoning and scope retrieval: notes about the tenant's
systems, references worth consulting, known hub associations, and cautions
against dead ends. Bodies stay opaque strings; consumers interpret them by
kind. Attachment requires the profile to exist — any status, since drafting
notes against a draft profile is part of onboarding — and unknown profiles
refuse rather than orphaning the note.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.model import ProfileService

logger = get_logger(__name__)


class AdvisoryKind(StrEnum):
    """Closed advisory vocabulary. Consumers switch on kind, never on text."""

    NOTE = "note"
    REFERENCE = "reference"
    HUB = "hub"
    CAUTION = "caution"


class AdvisoryRejectReason(StrEnum):
    """Closed refusal vocabulary. Orphaned notes refuse, never silently store."""

    NO_PROFILE = "no_profile"


class AdvisoryRejectedError(ValueError):
    """Attachment refused. Carries the machine-readable reason."""

    def __init__(self, reason: AdvisoryRejectReason, detail: str = "") -> None:
        super().__init__(f"advisory refused: {reason.value}" + (f": {detail}" if detail else ""))
        self.reason = reason
        self.detail = detail


class AdvisoryInput(BaseModel):
    """One reference item attached to a profile. Frozen and opaque by design."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant.")
    profile: str = Field(min_length=1, description="Profile name this attaches to.")
    kind: AdvisoryKind = Field(description="How consumers should read the body.")
    title: str = Field(min_length=1, description="Short label.")
    body: str = Field(default="", description="Opaque content, interpreted by kind.")
    tags: tuple[str, ...] = Field(default=(), description="Free-form facets for filtering.")


@runtime_checkable
class AdvisoryPort(Protocol):
    """Advisory intake and lookup. Attach validates; listing preserves order."""

    def attach(self, advisory: AdvisoryInput) -> AdvisoryInput:
        """Attach one advisory to its profile. Unknown profiles refuse."""
        ...

    def list_for(self, tenant_id: str, profile: str) -> list[AdvisoryInput]:
        """Return attached advisories in insertion order."""
        ...


class AdvisoryService:
    """Advisory port implementation. In-memory list; persistence owns history."""

    def __init__(self, profiles: ProfileService) -> None:
        self._profiles = profiles
        self._advisories: dict[tuple[str, str], list[AdvisoryInput]] = {}

    @traced("profiles.advisories.attach")
    @timed("profiles.advisories.attach")
    def attach(self, advisory: AdvisoryInput) -> AdvisoryInput:
        """Attach one advisory. Unknown profiles refuse with NO_PROFILE."""
        logger.debug(
            "advisory attach requested tenant_id=%s profile=%s kind=%s",
            advisory.tenant_id,
            advisory.profile,
            advisory.kind.value,
        )
        if self._profiles.get(advisory.tenant_id, advisory.profile) is None:
            logger.warning(
                "advisory rejected tenant_id=%s profile=%s reason=no_profile",
                advisory.tenant_id,
                advisory.profile,
            )
            raise AdvisoryRejectedError(
                AdvisoryRejectReason.NO_PROFILE,
                f"no profile {advisory.profile!r} for tenant {advisory.tenant_id!r}",
            )
        self._advisories.setdefault((advisory.tenant_id, advisory.profile), []).append(advisory)
        logger.info(
            "advisory attached tenant_id=%s profile=%s kind=%s",
            advisory.tenant_id,
            advisory.profile,
            advisory.kind.value,
        )
        return advisory

    def list_for(self, tenant_id: str, profile: str) -> list[AdvisoryInput]:
        """Return attached advisories in insertion order. Unknown profiles read empty."""
        advisories = list(self._advisories.get((tenant_id, profile), []))
        logger.debug(
            "advisories listed tenant_id=%s profile=%s count=%d",
            tenant_id,
            profile,
            len(advisories),
        )
        return advisories


__all__ = [
    "AdvisoryInput",
    "AdvisoryKind",
    "AdvisoryPort",
    "AdvisoryRejectReason",
    "AdvisoryRejectedError",
    "AdvisoryService",
]
