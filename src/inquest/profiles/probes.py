"""Probe definitions and result evaluation. No execution lives here.

A probe names a bounded check against a tenant system: what to check, where,
and how long to wait. Execution belongs to runtime adapters; this module owns
the contract they implement plus the pure evaluation of what they return:
summaries over a probe run and freshness checks against the clock.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


class ProbeStatus(StrEnum):
    """Closed outcome vocabulary. Timeout is infrastructure, not a verdict."""

    PASS = "pass"
    FAIL = "fail"
    TIMEOUT = "timeout"
    UNKNOWN = "unknown"


class ProbeDefinition(BaseModel):
    """One bounded check. Credentials never appear here; execution resolves them."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Probe name, unique per tenant scope.")
    datasource_id: str = Field(min_length=1, description="Owning datasource.")
    system: str = Field(min_length=1, description="Target system within the datasource.")
    kind: str = Field(
        default="connectivity",
        min_length=1,
        description="Probe kind, e.g. connectivity, credential, quota.",
    )
    timeout_ms: int = Field(default=5000, ge=1, description="Per-attempt budget.")
    parameters: dict[str, str] = Field(
        default_factory=dict, description="String-only knobs; never secrets."
    )


class ProbeResult(BaseModel):
    """One probe outcome. Times are UTC; the future never counts as fresh."""

    model_config = ConfigDict(frozen=True)

    probe: str = Field(min_length=1, description="Definition name that produced this.")
    status: ProbeStatus = Field(description="Outcome.")
    observed_at: datetime = Field(description="Observation time, UTC.")
    latency_ms: int | None = Field(default=None, ge=0, description="Elapsed time, if measured.")
    detail: str = Field(default="", description="Human-readable note.")

    @field_validator("observed_at")
    @classmethod
    def _require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("observed_at must carry timezone info")
        return value


class ProbeSummary(BaseModel):
    """Counts over one probe run. Healthy means non-empty and all passing."""

    model_config = ConfigDict(frozen=True)

    total: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    timed_out: int = Field(ge=0)
    unknown: int = Field(ge=0)
    healthy: bool = Field(description="True only when non-empty and all passed.")


@traced("profiles.summarize")
@timed("profiles.summarize")
def summarize(results: list[ProbeResult]) -> ProbeSummary:
    """Fold one probe run into counts plus a health verdict."""
    logger.debug("probe run summarizing total=%d", len(results))
    passed = sum(1 for result in results if result.status is ProbeStatus.PASS)
    failed = sum(1 for result in results if result.status is ProbeStatus.FAIL)
    timed_out = sum(1 for result in results if result.status is ProbeStatus.TIMEOUT)
    unknown = sum(1 for result in results if result.status is ProbeStatus.UNKNOWN)
    return ProbeSummary(
        total=len(results),
        passed=passed,
        failed=failed,
        timed_out=timed_out,
        unknown=unknown,
        healthy=bool(results) and failed == 0 and timed_out == 0 and unknown == 0,
    )


@traced("profiles.is_fresh")
@timed("profiles.is_fresh")
def is_fresh(result: ProbeResult, now: datetime, max_age: timedelta) -> bool:
    """Whether an observation still counts. Future timestamps never do."""
    age = (now - result.observed_at).total_seconds()
    return 0 <= age <= max_age.total_seconds()


@runtime_checkable
class ProbePort(Protocol):
    """Bounded probe execution. Runtime adapters implement this contract."""

    def run(self, definition: ProbeDefinition) -> ProbeResult:
        """Execute one probe within its timeout budget. Never raises for outcomes."""
        ...


__all__ = [
    "ProbeDefinition",
    "ProbePort",
    "ProbeResult",
    "ProbeStatus",
    "ProbeSummary",
    "is_fresh",
    "summarize",
]
