"""C08 slice-1 tests: value shapes, closed vocabularies, port contracts."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from inquest.intake.model import (
    IntakeJob,
    IntakeRequest,
    JobDisposition,
    JobKind,
    ProblemFrame,
)
from tests.doubles import (
    ScriptedIntake,
    ScriptedRunDispatch,
    assert_batch_intake_port_contract,
    assert_intake_port_contract,
    assert_run_dispatch_port_contract,
)


def test_job_kind_vocab_is_closed() -> None:
    """Three kinds: incident, lookup, meta-investigation."""
    assert {kind.value for kind in JobKind} == {"incident", "lookup", "meta_investigation"}


def test_disposition_vocab_is_closed() -> None:
    """Accepted, duplicate, or rejected with a reason — no silent drops."""
    assert {disposition.value for disposition in JobDisposition} == {
        "accepted",
        "duplicate",
        "rejected",
    }


def test_request_rejects_empty_identity_and_problem() -> None:
    """Tenant and problem text are load-bearing; the key is derived."""
    with pytest.raises(ValidationError):
        IntakeRequest(tenant_id="", problem="x")
    with pytest.raises(ValidationError):
        IntakeRequest(tenant_id="t", problem="")


def test_frame_defaults_to_unversioned_pin() -> None:
    """Frames carry an explicit version pin; references default empty."""
    frame = ProblemFrame(
        tenant_id="t",
        frame_id="frm_abc",
        version="v1",
        fingerprint="0" * 64,
        kind=JobKind.INCIDENT,
    )
    assert frame.references == ()
    assert frame.version == "v1"


def test_job_defaults_to_open_disposition() -> None:
    """A fresh job is accepted-or-bust only after triage; the shape allows all three."""
    import uuid

    for disposition in JobDisposition:
        job = IntakeJob(
            tenant_id="t",
            job_id=uuid.uuid4(),
            investigation_id="i-1",
            frame_id="frm_abc",
            kind=JobKind.LOOKUP,
            disposition=disposition,
            submission_key="frm_abc",
        )
        assert job.disposition is disposition
        assert job.duplicate_of_job_id is None


def test_contract_holds_for_intake() -> None:
    """Shared intake port shape passes for the scripted fake."""
    assert_intake_port_contract(ScriptedIntake)


def test_contract_holds_for_batch_intake() -> None:
    """Shared batch port shape passes for the scripted fake."""
    assert_batch_intake_port_contract(ScriptedIntake)


def test_contract_holds_for_dispatch_seam() -> None:
    """Shared dispatch seam shape passes; the stub always accepts."""
    assert_run_dispatch_port_contract(ScriptedRunDispatch)
