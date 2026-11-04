"""Tenant profile value types. Identity, scope, and lifecycle.

A profile pins what one tenant's investigation may touch: the systems in
scope, the exclusions off limits, and the revision of this description.
Lifecycle moves forward only; archived profiles are terminal and a put that
would move a stored profile illegally fails closed. The store holds the
latest revision per name; history, if needed, is a persistence concern.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


class ProfileStatus(StrEnum):
    """Closed lifecycle vocabulary. Terminal state has no outgoing edges."""

    DRAFT = "draft"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    ARCHIVED = "archived"


_ALLOWED: dict[ProfileStatus, frozenset[ProfileStatus]] = {
    ProfileStatus.DRAFT: frozenset({ProfileStatus.ACTIVE, ProfileStatus.ARCHIVED}),
    ProfileStatus.ACTIVE: frozenset({ProfileStatus.SUSPENDED, ProfileStatus.ARCHIVED}),
    ProfileStatus.SUSPENDED: frozenset({ProfileStatus.ACTIVE, ProfileStatus.ARCHIVED}),
    ProfileStatus.ARCHIVED: frozenset(),
}


class ProfileTransitionError(ValueError):
    """Illegal lifecycle move. Carries the attempted edge for logging."""

    def __init__(self, from_status: ProfileStatus, to_status: ProfileStatus) -> None:
        super().__init__(f"illegal profile transition: {from_status.value} -> {to_status.value}")
        self.from_status = from_status
        self.to_status = to_status


class SubjectRef(BaseModel):
    """One system in scope. Concrete identity, no content hash."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, description="Owning datasource.")
    system: str = Field(min_length=1, description="System name within the datasource.")
    dialect: str = Field(
        default="postgresql", description="Datasource dialect: postgresql or oracle."
    )
    namespace: str | None = Field(
        default=None, description="Schema/owner filter. None scans all visible."
    )


class VocabularyLocation(BaseModel):
    """One place a frozen term is known to live. Advisory at intake."""

    model_config = ConfigDict(frozen=True)

    location_kind: str = Field(description="One of: table_column, code_symbol, log_field.")
    ref: str = Field(min_length=1, description="Dotted path or symbol name.")
    datasource_id: str | None = Field(
        default=None, description="Owning datasource. None for code symbols."
    )


class VocabularyTerm(BaseModel):
    """One human-approved domain term. Empty aliases tuple means none."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Canonical snake_case name.")
    aliases: tuple[str, ...] = Field(default=(), description="Surface forms seen in the checkout.")
    locations: tuple[VocabularyLocation, ...] = Field(
        default=(), description="Where the term lives, added at review time."
    )
    provenance: str = Field(default="", description="Derivation run id plus sighting paths.")


class TenantProfile(BaseModel):
    """One pinned tenant scope. Models never mutate; transitions copy."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant.")
    name: str = Field(min_length=1, description="Profile name, unique per tenant.")
    subjects: tuple[SubjectRef, ...] = Field(default=(), description="Systems in scope.")
    exclusions: tuple[str, ...] = Field(
        default=(), description="Opaque out-of-scope selectors consumers interpret."
    )
    vocabulary: tuple[VocabularyTerm, ...] = Field(
        default=(), description="Frozen domain terms; empty means none."
    )
    revision: str = Field(min_length=1, description="Opaque pin of this description.")
    status: ProfileStatus = Field(default=ProfileStatus.DRAFT)


@traced("profiles.transition")
@timed("profiles.transition")
def transition_profile(profile: TenantProfile, to_status: ProfileStatus) -> TenantProfile:
    """Move a profile along one legal edge. Anything else fails closed."""
    if to_status not in _ALLOWED[profile.status]:
        logger.warning(
            "profile transition rejected tenant_id=%s name=%s from=%s to=%s",
            profile.tenant_id,
            profile.name,
            profile.status.value,
            to_status.value,
        )
        raise ProfileTransitionError(profile.status, to_status)
    return profile.model_copy(update={"status": to_status})


@runtime_checkable
class ProfilePort(Protocol):
    """Tenant profile store. Latest revision per name wins."""

    def get(self, tenant_id: str, name: str) -> TenantProfile | None:
        """Return the stored profile, or None when absent."""
        ...

    def list_for_tenant(self, tenant_id: str) -> list[TenantProfile]:
        """All profiles for one tenant, in name order."""
        ...

    def put(self, profile: TenantProfile) -> TenantProfile:
        """Upsert one profile, enforcing legal lifecycle moves. Returns it stored."""
        ...


class ProfileService:
    """Profile port implementation. In-memory map; persistence owns history."""

    def __init__(self) -> None:
        self._profiles: dict[tuple[str, str], TenantProfile] = {}

    @traced("profiles.get")
    @timed("profiles.get")
    def get(self, tenant_id: str, name: str) -> TenantProfile | None:
        """Return the stored profile, or None when absent."""
        stored = self._profiles.get((tenant_id, name))
        logger.debug(
            "profile read tenant_id=%s name=%s found=%s",
            tenant_id,
            name,
            stored is not None,
        )
        return stored

    @traced("profiles.list")
    @timed("profiles.list")
    def list_for_tenant(self, tenant_id: str) -> list[TenantProfile]:
        """All profiles for one tenant, in name order."""
        names = sorted(name for tenant, name in self._profiles if tenant == tenant_id)
        profiles = [self._profiles[(tenant_id, name)] for name in names]
        logger.debug("profiles listed tenant_id=%s count=%d", tenant_id, len(profiles))
        return profiles

    @traced("profiles.put")
    @timed("profiles.put")
    def put(self, profile: TenantProfile) -> TenantProfile:
        """Upsert one profile, enforcing legal lifecycle moves. Returns it stored."""
        logger.debug(
            "profile save requested tenant_id=%s name=%s status=%s",
            profile.tenant_id,
            profile.name,
            profile.status.value,
        )
        key = (profile.tenant_id, profile.name)
        existing = self._profiles.get(key)
        if existing is not None and existing != profile:
            if existing.status != profile.status:
                transition_profile(existing, profile.status)
            self._profiles[key] = profile
        elif existing is None:
            self._profiles[key] = profile
        logger.info(
            "profile stored tenant_id=%s name=%s status=%s",
            profile.tenant_id,
            profile.name,
            self._profiles[key].status.value,
        )
        return self._profiles[key]


__all__ = [
    "ProfilePort",
    "ProfileService",
    "ProfileStatus",
    "ProfileTransitionError",
    "SubjectRef",
    "TenantProfile",
    "VocabularyLocation",
    "VocabularyTerm",
    "transition_profile",
]
