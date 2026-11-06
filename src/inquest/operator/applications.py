"""Application records. Tenant-owned app identity plus repo resolvability.

An application names the repos, services, and systems one tenant treats as
a unit. Validation resolves every repo against the registry and checks the
asserted service union; inventing repos or services fails closed. Human
review (operator record) decides; this module only reports findings.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


class ApplicationProfile(BaseModel):
    """One onboarded application. The unit operators think in."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    name: str = Field(min_length=1, description="Unique per tenant, immutable.")
    repos: tuple[str, ...] = Field(default=(), description="repo_roots with RegistryDetails rows.")
    services: tuple[str, ...] = Field(
        default=(), description="Asserted, subset of the repo service union."
    )
    systems: tuple[dict[str, str], ...] = Field(
        default=(), description="datasource and system pairs."
    )
    owner_team: str = Field(default="", description="Accountable team.")
    contact: str = Field(default="", description="Human channel; HITL fallback link.")
    revision: str = Field(default="", description="Content hash, system-minted.")
    status: str = Field(default="draft", description="draft, active, suspended, archived.")


class Finding(BaseModel):
    """One validation finding. Errors block; warnings annotate."""

    model_config = ConfigDict(frozen=True)

    severity: str = Field(description="error or warning.")
    code: str = Field(description="Machine-readable finding kind.")
    detail: str = Field(default="", description="Human-readable note, no secrets.")


@runtime_checkable
class ApplicationRepoResolver(Protocol):
    """Registry reads for validation. Unknown roots answer None, never raise."""

    async def repo_services(self, repo_root: str) -> tuple[str, ...] | None:
        """Services a captured repo hosts, or None when never captured."""
        ...


@traced("operator.application.validate")
@timed("operator.application.validate")
async def validate_application(
    profile: ApplicationProfile, resolver: ApplicationRepoResolver
) -> tuple[Finding, ...]:
    """Check repos resolve and services stay inside the repo union.

    Errors: invented repos or services (fail closed at review). Warnings:
    sibling-relevant overlaps are the reviewer's call, recorded here.
    """
    findings: list[Finding] = []
    if not profile.services:
        findings.append(
            Finding(severity="error", code="no-services", detail="no services asserted")
        )
    union: set[str] = set()
    for repo_root in profile.repos:
        services = await resolver.repo_services(repo_root)
        if services is None:
            findings.append(
                Finding(
                    severity="error",
                    code="unknown-repo",
                    detail=f"repo not captured: {repo_root[:128]}",
                )
            )
            continue
        union.update(services)
    for service in profile.services:
        if service not in union:
            findings.append(
                Finding(
                    severity="error",
                    code="invented-service",
                    detail=f"service served by no listed repo: {service[:128]}",
                )
            )
    if not profile.owner_team or not profile.contact:
        findings.append(
            Finding(
                severity="warning",
                code="no-owner",
                detail="owner team and contact required at review",
            )
        )
    logger.debug(
        "application validated tenant_id=%s name=%s findings=%d",
        profile.tenant_id,
        profile.name,
        len(findings),
    )
    return tuple(findings)


def union_services(
    entries: tuple[tuple[str, tuple[str, ...]], ...],
) -> tuple[str, ...]:
    """Union of repo service lists, sorted. Pure helper for review display."""
    union: set[str] = set()
    for _, services in entries:
        union.update(services)
    return tuple(sorted(union))


__all__ = [
    "ApplicationProfile",
    "ApplicationRepoResolver",
    "Finding",
    "union_services",
    "validate_application",
]
