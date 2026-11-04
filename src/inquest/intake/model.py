"""Intake values and ports. References in, framed jobs out, never shared.

The front door is deterministic: one problem per call, fingerprint identity,
closed kind vocabulary with the lookup carve-out, one job with a disposition,
one validated dispatch intent for the sketched orchestration seam.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from inquest.evidence.model import EvidenceRow
from inquest.profiles.dispatch import DispatchIntent, DispatchTarget
from inquest.reasoning.model import ClaimDraft


class JobKind(StrEnum):
    """Closed investigation-kind vocabulary. Decided, never inferred."""

    INCIDENT = "incident"
    LOOKUP = "lookup"
    META_INVESTIGATION = "meta_investigation"


class JobDisposition(StrEnum):
    """Closed triage verdict vocabulary. Every job lands one with a reason."""

    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    REJECTED = "rejected"


class FrameReference(BaseModel):
    """One extracted reference. Grounded kinds arrive with a vocabulary."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["investigation", "table", "column", "datasource", "term"] = Field(
        description="Reference kind."
    )
    value: str = Field(min_length=1, description="UUID, grounded name, or extracted term.")


class ProblemFrame(BaseModel):
    """One frozen frame. Referenced opaquely by reasoning and verification."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    frame_id: str = Field(min_length=1, description="Deterministic frm_ prefixed id.")
    version: str = Field(min_length=1, description="Frozen frame-schema pin.")
    fingerprint: str = Field(min_length=1, description="Tenant plus normalized text hash.")
    kind: JobKind = Field(description="Decided kind; carve-outs outrank heuristics.")
    references: tuple[FrameReference, ...] = Field(default=(), description="Extracted references.")


class IntentTemplate(BaseModel):
    """Caller-supplied intent overrides. Every field optional; kind table fills gaps."""

    model_config = ConfigDict(frozen=True)

    profile: str | None = Field(default=None, description="Profile name to run under.")
    action: str | None = Field(default=None, description="Dotted action, e.g. probe.run.")
    target: DispatchTarget | None = Field(default=None, description="System override.")
    capability: str | None = Field(default=None, description="Grant capability override.")
    resource: str | None = Field(default=None, description="Grant resource override.")
    probe: str | None = Field(default=None, description="Probe definition name, if any.")
    not_before: datetime | None = Field(default=None, description="Earliest start, UTC.")
    max_attempts: int | None = Field(default=None, ge=1, description="Attempt budget.")

    @field_validator("not_before")
    @classmethod
    def _require_utc(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("not_before must carry timezone info")
        return value


class IntakeRequest(BaseModel):
    """One intake ask. A problem plus its owning tenant, nothing else."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    problem: str = Field(min_length=1, description="Problem text as received.")
    intent: IntentTemplate | None = Field(
        default=None, description="Intent template override; kind table fills gaps."
    )


class IntakeJob(BaseModel):
    """One triaged job. The disposition says why work did or did not start."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    job_id: uuid.UUID = Field(description="Job identity, minted on accept.")
    investigation_id: str = Field(min_length=1, description="Run scope, minted on accept.")
    frame_id: str = Field(min_length=1, description="Frozen frame this job serves.")
    kind: JobKind = Field(description="Decided kind.")
    disposition: JobDisposition = Field(description="Triage verdict.")
    reason: str = Field(default="", description="Why this disposition, in one line.")
    duplicate_of_job_id: uuid.UUID | None = Field(
        default=None, description="Original job when duplicate."
    )
    submission_key: str = Field(min_length=1, description="Derived replay key.")


class BatchIntakeRequest(BaseModel):
    """One batch ask. A tenant plus its ordered items, nothing else."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    items: tuple[IntakeRequest, ...] = Field(
        min_length=1, description="Ordered items; each item tenant must match."
    )


class BatchIntakeResult(BaseModel):
    """One batch answer. Jobs in input order; counts derived, never stored."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    jobs: tuple[IntakeJob, ...] = Field(description="One job per item, in input order.")


class RunDispatchResult(BaseModel):
    """Sketched orchestration answer. Accepted today always; C01 decides later."""

    model_config = ConfigDict(frozen=True)

    accepted: bool = Field(description="True when the run was queued.")
    note: str = Field(default="", description="Machine-readable outcome note.")


class LookupResult(BaseModel):
    """Banked rows for a referenced run. Empty rows are valid; absence is explicit."""

    model_config = ConfigDict(frozen=True)

    investigation_id: str = Field(min_length=1, description="Referenced run.")
    rows: tuple[EvidenceRow, ...] = Field(default=(), description="Live banked rows, citable.")
    missing: tuple[str, ...] = Field(default=(), description="Cited refs with no live row.")
    found: bool = Field(default=False, description="Whether the run had visible claims.")


@runtime_checkable
class ClaimSourcePort(Protocol):
    """Claims by investigation. Tenant predicate on every row; defined by C08."""

    async def list_for_investigation(
        self, tenant_id: str, investigation_id: str
    ) -> list[ClaimDraft]:
        """Claim drafts in turn order."""
        ...


@runtime_checkable
class IntakePort(Protocol):
    """Accept problems. Deterministic: same request, same recorded job."""

    async def accept(self, request: IntakeRequest) -> IntakeJob:
        """Frame, triage, and record. Replays return the recorded job."""
        ...


@runtime_checkable
class BatchIntakePort(Protocol):
    """Accept batches. Deterministic: same envelope, same recorded jobs."""

    async def accept_batch(self, request: BatchIntakeRequest) -> BatchIntakeResult:
        """Validate the envelope, then accept each item in order."""
        ...


@runtime_checkable
class RunDispatchPort(Protocol):
    """Orchestration seam, sketched for C01. Intake defines it; C01 implements it."""

    async def submit(self, intent: DispatchIntent) -> RunDispatchResult:
        """Queue one validated intent. The stub always accepts."""
        ...


__all__ = [
    "BatchIntakePort",
    "BatchIntakeRequest",
    "BatchIntakeResult",
    "ClaimSourcePort",
    "FrameReference",
    "IntakeJob",
    "IntakePort",
    "IntakeRequest",
    "IntentTemplate",
    "JobDisposition",
    "JobKind",
    "LookupResult",
    "ProblemFrame",
    "RunDispatchPort",
    "RunDispatchResult",
]
