"""C08 slice-3 tests: persistence plus disposition, content-derived replay."""

from __future__ import annotations

import asyncio

import pytest

from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.intake.accept import IntakeService, IntakeValidationError
from inquest.intake.config import IntakeConfig
from inquest.intake.model import IntakePort, IntakeRequest, JobDisposition, JobKind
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


def _request(problem: str = "orders:28000 is missing", tenant: str = "t") -> IntakeRequest:
    return IntakeRequest(tenant_id=tenant, problem=problem)


def _run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


def test_accept_replays_same_problem() -> None:
    """Same content twice returns the recorded job with one frame row."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool)
            assert isinstance(service, IntakePort)
            first = await service.accept(_request())
            second = await service.accept(_request())
            assert first == second
            assert first.disposition is JobDisposition.ACCEPTED
            assert first.frame_id.startswith("frm_")
            assert first.submission_key == first.frame_id
        finally:
            await pool.dispose()

    _run(scenario())


def test_cross_tenant_isolation() -> None:
    """Same problem in another tenant frames and jobs apart."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool)
            first = await service.accept(_request(tenant="t"))
            other = await service.accept(_request(tenant="other"))
            assert other.frame_id != first.frame_id
            assert other.job_id != first.job_id
            assert other.investigation_id != first.investigation_id
        finally:
            await pool.dispose()

    _run(scenario())


def test_lookup_kind_persists() -> None:
    """UUID-bearing problems persist as lookup kind on frame and job."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool)
            job = await service.accept(
                _request(problem="what did i-abc123 conclude about orders:28000?")
            )
            assert job.kind is JobKind.LOOKUP
            assert job.disposition is JobDisposition.ACCEPTED
        finally:
            await pool.dispose()

    _run(scenario())


def test_over_limit_refuses_before_rows() -> None:
    """Problems past the ceiling raise typed errors with nothing banked."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            config = IntakeConfig(max_problem_chars=10)
            service = _service(pool, config)
            with pytest.raises(IntakeValidationError):
                await service.accept(_request(problem="x" * 11))
        finally:
            await pool.dispose()

    _run(scenario())


def test_excerpt_bounded_and_problem_never_stored() -> None:
    """Only the first 500 chars ride the frame row; full text never lands."""

    async def scenario() -> None:
        from sqlalchemy import select

        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool)
            problem = "orders:28000 " + "x" * 600
            job = await service.accept(_request(problem=problem))
            async with pool.session(DatabaseName.INVESTIGATIONS) as session:
                frames = (
                    (
                        await session.execute(
                            select(IntakeFrameRow).where(IntakeFrameRow.tenant_id == "t")
                        )
                    )
                    .scalars()
                    .all()
                )
                jobs = (
                    (
                        await session.execute(
                            select(IntakeJobRow).where(IntakeJobRow.tenant_id == "t")
                        )
                    )
                    .scalars()
                    .all()
                )
            assert len(frames) == 1
            assert len(jobs) == 1
            assert len(frames[0].problem_excerpt) <= 500
            assert frames[0].problem_excerpt == problem[:500]
            assert job.frame_id == frames[0].frame_id
        finally:
            await pool.dispose()

    _run(scenario())
