"""Operator-record lifecycle. Requested to archived; human review gates activation.

Transitions are a closed table: the only legal moves are the listed edges,
and activation requires a completed record plus a human decision. Identical
rewrites replay the recorded row.
"""

from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_RECORD_EDGES: dict[str, frozenset[str]] = {
    "requested": frozenset({"validating", "archived"}),
    "validating": frozenset({"proving", "returned", "archived"}),
    "proving": frozenset({"in_review", "returned", "archived"}),
    "in_review": frozenset({"active", "returned", "archived"}),
    "returned": frozenset({"validating", "archived"}),
    "active": frozenset({"archived"}),
    "archived": frozenset(),
}
"""Legal moves. Missing edges fail closed; terminal state has no outgoing edge."""


class RecordTransitionError(ValueError):
    """Illegal record move. Carries the attempted edge for logging."""

    def __init__(self, from_status: str, to_status: str) -> None:
        super().__init__(f"illegal record transition: {from_status} -> {to_status}")
        self.from_status = from_status
        self.to_status = to_status


class OperatorRecord(BaseModel):
    """One onboarding lifecycle record. Frozen; transitions copy."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    kind: str = Field(min_length=1, description="tenant, profile, application, membership.")
    state: str = Field(default="requested", description="Lifecycle state.")
    requester: str = Field(default="", description="Requesting user id.")
    reason: str = Field(default="", description="Why, with ticket ref where present.")
    validation_report: dict[str, object] = Field(
        default_factory=dict, description="Itemized machine checks."
    )
    probe_evidence: tuple[str, ...] = Field(default=(), description="Probe run refs backing prove.")
    approved_revision: str = Field(default="", description="Minted on approval.")
    reviewer: str = Field(default="", description="Deciding user id.")
    decision: str = Field(default="", description="approve, reject, return, or empty.")


@traced("operator.record.transition")
@timed("operator.record.transition")
def transition_record(record: OperatorRecord, to_state: str) -> OperatorRecord:
    """Move one record along a legal edge. Anything else fails closed."""
    if to_state not in _RECORD_EDGES.get(record.state, frozenset()):
        raise RecordTransitionError(record.state, to_state)
    return record.model_copy(update={"state": to_state})


def mint_revision(canonical: str) -> str:
    """Content hash of the normalized shape. Operators never supply it."""
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def review_record(
    record: OperatorRecord,
    reviewer: str,
    decision: str,
    approved_revision: str = "",
) -> OperatorRecord:
    """Decide a record in review. Approve mints nothing here; revision arrives validated.

    approve requires an approved revision and moves to active; reject archives
    with the reason on the record; return sends it back for rework. Anything
    outside in_review fails closed; unknown verdicts fail closed.
    """
    if record.state != "in_review":
        raise RecordTransitionError(record.state, decision)
    if decision == "approve":
        if not approved_revision:
            raise ValueError("approval requires an approved revision")
        return record.model_copy(
            update={
                "state": "active",
                "reviewer": reviewer,
                "decision": decision,
                "approved_revision": approved_revision,
            }
        )
    if decision == "reject":
        return record.model_copy(
            update={"state": "archived", "reviewer": reviewer, "decision": decision}
        )
    if decision == "return":
        return record.model_copy(
            update={"state": "returned", "reviewer": reviewer, "decision": decision}
        )
    raise ValueError(f"unknown review decision: {decision}")


def canonical_shape(parts: dict[str, object]) -> str:
    """Deterministic rendering for hashing. Sorted keys, compact separators."""
    return json.dumps(parts, sort_keys=True, separators=(",", ":"))


__all__ = [
    "OperatorRecord",
    "RecordTransitionError",
    "canonical_shape",
    "mint_revision",
    "review_record",
    "transition_record",
]
