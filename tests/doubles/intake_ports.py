"""Intake port fakes for consumer tests. Deterministic, no I/O."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable

from inquest.intake.model import (
    BatchIntakePort,
    BatchIntakeRequest,
    BatchIntakeResult,
    ClaimSourcePort,
    IntakeJob,
    IntakePort,
    IntakeRequest,
    JobDisposition,
    JobKind,
    RunDispatchPort,
    RunDispatchResult,
)
from inquest.profiles.dispatch import DispatchIntent
from inquest.reasoning.model import ClaimDraft


class ScriptedIntake:
    """Intake port fake keyed by (tenant, problem). Replays return recorded."""

    def __init__(self) -> None:
        self._jobs: dict[tuple[str, str], IntakeJob] = {}
        self._dup_jobs: dict[tuple[str, str, int], IntakeJob] = {}
        self.accepted: list[IntakeRequest] = []

    async def accept(self, request: IntakeRequest) -> IntakeJob:
        """Record-or-replay one job. New problems mint job and investigation ids."""
        self.accepted.append(request)
        key = (request.tenant_id, request.problem)
        stored = self._jobs.get(key)
        if stored is not None:
            return stored
        job = IntakeJob(
            tenant_id=request.tenant_id,
            job_id=uuid.uuid4(),
            investigation_id=f"i-{uuid.uuid4().hex[:12]}",
            frame_id=f"frm_{abs(hash((request.tenant_id, request.problem))) % (16**12):012x}",
            kind=JobKind.INCIDENT,
            disposition=JobDisposition.ACCEPTED,
            reason="scripted accept",
            submission_key=f"frm_{abs(hash((request.tenant_id, request.problem))) % (16**12):012x}",
        )
        self._jobs[key] = job
        return job

    async def accept_batch(self, request: BatchIntakeRequest) -> BatchIntakeResult:
        """Record-or-replay per item in order. Repeats record duplicates."""
        jobs: list[IntakeJob] = []
        seen: dict[tuple[str, str], int] = {}
        first_job: dict[tuple[str, str], IntakeJob] = {}
        for item in request.items:
            key = (item.tenant_id, item.problem)
            prior = seen.get(key, 0)
            seen[key] = prior + 1
            if prior == 0:
                job = await self.accept(item)
                first_job[key] = job
                jobs.append(job)
                continue
            dup_key = (item.tenant_id, item.problem, prior)
            stored = self._dup_jobs.get(dup_key)
            if stored is None:
                original = first_job[key]
                stored = IntakeJob(
                    tenant_id=item.tenant_id,
                    job_id=uuid.uuid4(),
                    investigation_id=f"i-{uuid.uuid4().hex[:12]}",
                    frame_id=original.frame_id,
                    kind=original.kind,
                    disposition=JobDisposition.DUPLICATE,
                    reason=f"duplicate of job {original.job_id}",
                    duplicate_of_job_id=original.job_id,
                    submission_key=f"{original.frame_id}:dup{prior}",
                )
                self._dup_jobs[dup_key] = stored
            jobs.append(stored)
        return BatchIntakeResult(tenant_id=request.tenant_id, jobs=tuple(jobs))


class ScriptedClaimSource:
    """Claim source fake keyed by (tenant, investigation). Tenant-scoped reads."""

    def __init__(self, *claims: ClaimDraft) -> None:
        self._claims: list[ClaimDraft] = list(claims)

    def stage(self, claim: ClaimDraft) -> None:
        """Stage one claim. Tests only."""
        self._claims.append(claim)

    async def list_for_investigation(
        self, tenant_id: str, investigation_id: str
    ) -> list[ClaimDraft]:
        """Return claims for one investigation, tenant predicate enforced."""
        return [
            claim
            for claim in self._claims
            if claim.tenant_id == tenant_id and claim.investigation_id == investigation_id
        ]


class ScriptedRunDispatch:
    """Run dispatch fake. Records intents, always accepts."""

    def __init__(self) -> None:
        self.submitted: list[DispatchIntent] = []

    async def submit(self, intent: DispatchIntent) -> RunDispatchResult:
        """Record one intent. Returns accepted."""
        self.submitted.append(intent)
        return RunDispatchResult(accepted=True, note="scripted accept")


def _request(**overrides: object) -> IntakeRequest:
    fields: dict[str, object] = {
        "tenant_id": "t",
        "problem": "checkout 500 on /orders",
    }
    fields.update(overrides)
    return IntakeRequest(**fields)  # type: ignore[arg-type]


def assert_intake_port_contract(make: Callable[[], IntakePort]) -> None:
    """Shared intake port shape: replay returns recorded, tenants stay apart."""

    async def _check() -> None:
        port = make()
        assert isinstance(port, IntakePort)
        first = await port.accept(_request())
        assert isinstance(first, IntakeJob)
        assert first.disposition is JobDisposition.ACCEPTED
        replay = await port.accept(_request())
        assert replay == first
        other = await port.accept(_request(tenant_id="other"))
        assert other.job_id != first.job_id
        assert other.investigation_id != first.investigation_id

    asyncio.run(_check())


def assert_batch_intake_port_contract(make: Callable[[], BatchIntakePort]) -> None:
    """Shared batch port shape: order, per-item replay, repeats duplicate, tenants apart."""

    def _batch(*problems: str, tenant: str = "t") -> BatchIntakeRequest:
        return BatchIntakeRequest(
            tenant_id=tenant,
            items=tuple(IntakeRequest(tenant_id=tenant, problem=text) for text in problems),
        )

    async def _check() -> None:
        port = make()
        assert isinstance(port, BatchIntakePort)
        first = await port.accept_batch(_batch("alpha broke", "beta broke"))
        assert [job.disposition for job in first.jobs] == [
            JobDisposition.ACCEPTED,
            JobDisposition.ACCEPTED,
        ]
        replay = await port.accept_batch(_batch("alpha broke", "beta broke"))
        assert replay == first
        duped = await port.accept_batch(_batch("alpha broke", "gamma broke", "alpha broke"))
        assert [job.disposition for job in duped.jobs] == [
            JobDisposition.ACCEPTED,
            JobDisposition.ACCEPTED,
            JobDisposition.DUPLICATE,
        ]
        assert duped.jobs[2].duplicate_of_job_id == duped.jobs[0].job_id
        assert duped.jobs[2].frame_id == duped.jobs[0].frame_id
        other = await port.accept_batch(_batch("alpha broke", tenant="other"))
        assert other.jobs[0].job_id != first.jobs[0].job_id
        assert other.jobs[0].disposition is JobDisposition.ACCEPTED

    asyncio.run(_check())


def assert_run_dispatch_port_contract(make: Callable[[], RunDispatchPort]) -> None:
    """Shared dispatch seam shape: validated intents submit accepted."""

    async def _check() -> None:
        from inquest.profiles.dispatch import DispatchTarget

        port = make()
        assert isinstance(port, RunDispatchPort)
        result = await port.submit(
            DispatchIntent(
                tenant_id="t",
                name="triage",
                profile="checkout",
                action="probe.run",
                target=DispatchTarget(datasource_id="shop", system="catalog"),
                capability="probe.run",
                resource="shop",
                dispatch_key="frm_abc123",
            )
        )
        assert isinstance(result, RunDispatchResult)

    asyncio.run(_check())


def assert_claim_source_port_contract(make: Callable[[], ClaimSourcePort]) -> None:
    """Shared claim source shape: missing scope reads empty, writes round-trip."""

    async def _check() -> None:
        port = make()
        assert isinstance(port, ClaimSourcePort)
        assert await port.list_for_investigation("t", "missing") == []
        staged = ClaimDraft(tenant_id="t", investigation_id="i", statement="x broke")
        stage = getattr(port, "stage", None)
        if callable(stage):
            stage(staged)
            assert await port.list_for_investigation("t", "i") == [staged]
            assert await port.list_for_investigation("other", "i") == []

    asyncio.run(_check())


__all__ = [
    "ScriptedClaimSource",
    "ScriptedIntake",
    "ScriptedRunDispatch",
    "assert_batch_intake_port_contract",
    "assert_claim_source_port_contract",
    "assert_intake_port_contract",
    "assert_run_dispatch_port_contract",
]
