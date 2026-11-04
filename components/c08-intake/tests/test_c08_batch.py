"""C08 batch tests: envelope, ordering, partial failure, per-item replay."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select

from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.intake.accept import IntakeService, IntakeValidationError, plan_batch
from inquest.intake.config import IntakeConfig
from inquest.intake.model import (
    BatchIntakePort,
    BatchIntakeRequest,
    IntakeRequest,
    IntentTemplate,
    JobDisposition,
)
from inquest.intake.persistence.models import IntakeFrameRow, IntakeJobRow
from inquest.intake.services import build_intake_accept_service
from inquest.profiles.model import ProfileStatus, SubjectRef, TenantProfile
from tests.doubles import AllowAllGrants, PresetProfiles, ScriptedRunDispatch


def _wiring() -> tuple[PresetProfiles, AllowAllGrants, ScriptedRunDispatch]:
    profiles = PresetProfiles(
        *(
            TenantProfile(
                tenant_id=tenant,
                name="checkout",
                subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
                revision="rev-1",
                status=ProfileStatus.ACTIVE,
            )
            for tenant in ("t", "other")
        )
    )
    return profiles, AllowAllGrants(), ScriptedRunDispatch()


def _service(pool: EnginePool, config: IntakeConfig | None = None) -> IntakeService:
    profiles, grants, run_dispatch = _wiring()
    return build_intake_accept_service(pool, profiles, grants, run_dispatch, config)


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


async def _setup(pool: EnginePool) -> None:
    async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
        await conn.run_sync(InvestigationsBase.metadata.create_all)


def _request(problem: str, tenant: str = "t") -> IntakeRequest:
    return IntakeRequest(tenant_id=tenant, problem=problem)


def _batch(*problems: str, tenant: str = "t") -> BatchIntakeRequest:
    return BatchIntakeRequest(
        tenant_id=tenant, items=tuple(_request(text, tenant) for text in problems)
    )


async def _row_counts(pool: EnginePool, tenant: str) -> tuple[int, int]:
    async with pool.session(DatabaseName.INVESTIGATIONS) as session:
        frames = (
            (
                await session.execute(
                    select(IntakeFrameRow).where(IntakeFrameRow.tenant_id == tenant)
                )
            )
            .scalars()
            .all()
        )
        jobs = (
            (await session.execute(select(IntakeJobRow).where(IntakeJobRow.tenant_id == tenant)))
            .scalars()
            .all()
        )
    return len(frames), len(jobs)


def _run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


def test_plan_batch_maps_repeats_deterministically() -> None:
    """Equal normalized fingerprints map repeats to first indices, order-stable."""
    fingerprints, first_seen, repeats = plan_batch(
        "t", ["alpha broke", "beta broke", "  ALPHA   broke "]
    )
    assert len(fingerprints) == 3
    assert fingerprints[0] == fingerprints[2] != fingerprints[1]
    assert first_seen == [0, 1]
    assert repeats == {2: 0}
    again = plan_batch("t", ["alpha broke", "beta broke", "  ALPHA   broke "])
    assert again == (fingerprints, first_seen, repeats)


def test_envelope_violations_raise_with_zero_rows() -> None:
    """Bad envelopes fail closed before any frame or job row."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool, IntakeConfig(max_batch_items=2))
            assert isinstance(service, BatchIntakePort)
            bad = [
                BatchIntakeRequest(tenant_id=" ", items=(_request("alpha broke"),)),
                _batch("a", "b", "c"),
                BatchIntakeRequest(
                    tenant_id="t",
                    items=(_request("alpha broke"), _request("beta broke", "other")),
                ),
                _batch(" "),
                _batch("y" * 4001),
            ]
            for request in bad:
                with pytest.raises(IntakeValidationError):
                    await service.accept_batch(request)
            assert await _row_counts(pool, "t") == (0, 0)
            assert await _row_counts(pool, "other") == (0, 0)
        finally:
            await pool.dispose()

    _run(scenario())


def test_ordering_partial_failure_and_duplicates() -> None:
    """Accepted, refused, and repeated items land in input order with verdicts."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool)
            refused = IntakeRequest(
                tenant_id="t",
                problem="unknown area broke",
                intent=IntentTemplate(profile="missing"),
            )
            request = BatchIntakeRequest(
                tenant_id="t",
                items=(
                    _request("alpha broke"),
                    refused,
                    _request("alpha broke"),
                ),
            )
            result = await service.accept_batch(request)
            assert [job.disposition for job in result.jobs] == [
                JobDisposition.ACCEPTED,
                JobDisposition.REJECTED,
                JobDisposition.DUPLICATE,
            ]
            first, _, dup = result.jobs
            assert dup.duplicate_of_job_id == first.job_id
            assert dup.frame_id == first.frame_id
            assert dup.submission_key == f"{first.frame_id}:dup1"
            assert dup.reason == f"duplicate of job {first.job_id}"
            assert result.jobs[1].reason.startswith("dispatch refused")
            assert await _row_counts(pool, "t") == (2, 3)
        finally:
            await pool.dispose()

    _run(scenario())


def test_whole_batch_replay_records_nothing_new() -> None:
    """Resubmitting an envelope returns recorded rows with zero new writes."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool)
            request = _batch("alpha broke", "beta broke", "alpha broke")
            first = await service.accept_batch(request)
            before = await _row_counts(pool, "t")
            second = await service.accept_batch(request)
            assert second == first
            assert await _row_counts(pool, "t") == before
            assert before == (2, 3)
        finally:
            await pool.dispose()

    _run(scenario())


def test_cross_tenant_batches_stay_apart() -> None:
    """Same problems under another tenant frame and job apart, never duplicate."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool)
            first = await service.accept_batch(_batch("alpha broke", "alpha broke"))
            other = await service.accept_batch(_batch("alpha broke", "alpha broke", tenant="other"))
            assert [job.disposition for job in other.jobs] == [
                JobDisposition.ACCEPTED,
                JobDisposition.DUPLICATE,
            ]
            assert other.jobs[0].job_id != first.jobs[0].job_id
            assert other.jobs[0].frame_id != first.jobs[0].frame_id
            assert other.jobs[1].duplicate_of_job_id == other.jobs[0].job_id
        finally:
            await pool.dispose()

    _run(scenario())
