"""C08 determinism proof: replay identity, tenant symmetry, no live backends.

Every test here runs on sqlite in-memory with zero rows of staging state.
No Docker, no ES, no PG, no network — byte-identical input yields
byte-identical stored rows, and tenants never read each other.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select

from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.intake.accept import IntakeService, IntakeValidationError
from inquest.intake.model import IntakeRequest, JobDisposition, JobKind
from inquest.intake.persistence.models import IntakeFrameRow, IntakeJobRow
from inquest.intake.persistence.stores import DbFrameStore, DbJobStore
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


def _service(pool: EnginePool) -> IntakeService:
    profiles, grants, run_dispatch = _wiring()
    return build_intake_accept_service(pool, profiles, grants, run_dispatch)


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


async def _setup(pool: EnginePool) -> None:
    async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
        await conn.run_sync(InvestigationsBase.metadata.create_all)


def _run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


async def _counts(pool: EnginePool, tenant: str) -> tuple[int, int]:
    async with pool.session(DatabaseName.INVESTIGATIONS) as session:
        frames = (
            await session.execute(
                select(func.count())
                .select_from(IntakeFrameRow)
                .where(IntakeFrameRow.tenant_id == tenant)
            )
        ).scalar_one()
        jobs = (
            await session.execute(
                select(func.count())
                .select_from(IntakeJobRow)
                .where(IntakeJobRow.tenant_id == tenant)
            )
        ).scalar_one()
        return int(frames), int(jobs)


def test_replay_writes_single_frame_and_job() -> None:
    """Same tenant plus same problem twice: one frame row, one job row."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool)
            request = IntakeRequest(tenant_id="t", problem="orders:28000 is missing")
            first = await service.accept(request)
            second = await service.accept(request)
            assert first == second
            assert await _counts(pool, "t") == (1, 1)
        finally:
            await pool.dispose()

    _run(scenario())


def test_tenant_symmetry_no_cross_reads() -> None:
    """Same problem in two tenants: disjoint rows, neither reads the other."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool)
            first = await service.accept(IntakeRequest(tenant_id="t", problem="orders:28000"))
            other = await service.accept(IntakeRequest(tenant_id="other", problem="orders:28000"))
            assert first.frame_id != other.frame_id
            assert await _counts(pool, "t") == (1, 1)
            assert await _counts(pool, "other") == (1, 1)
            from sqlalchemy import select as _select

            from inquest.intake.persistence.models import IntakeFrameRow as _FrameRow

            frames = DbFrameStore(pool)
            jobs = DbJobStore(pool)
            assert await jobs.get_by_submission_key("t", other.frame_id) is None
            assert await jobs.get_by_submission_key("other", first.frame_id) is None
            assert await jobs.list_for_frame("t", other.frame_id) == []
            assert await jobs.list_for_frame("other", first.frame_id) == []
            async with pool.session(DatabaseName.INVESTIGATIONS) as session:
                other_fp = (
                    await session.execute(
                        _select(_FrameRow.fingerprint).where(
                            _FrameRow.tenant_id == "other",
                            _FrameRow.frame_id == other.frame_id,
                        )
                    )
                ).scalar_one()
            assert await frames.get_by_fingerprint("t", str(other_fp)) is None
        finally:
            await pool.dispose()

    _run(scenario())


def test_incident_kind_and_refs_persist() -> None:
    """Claim-free incident narrative persists kind plus identifier refs."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool)
            job = await service.accept(
                IntakeRequest(tenant_id="t", problem="orders:28000 is missing, check offer_id")
            )
            assert job.kind is JobKind.INCIDENT
            assert job.disposition is JobDisposition.ACCEPTED
            assert job.submission_key == job.frame_id
            async with pool.session(DatabaseName.INVESTIGATIONS) as session:
                row = (
                    (
                        await session.execute(
                            select(IntakeFrameRow).where(
                                IntakeFrameRow.tenant_id == "t",
                                IntakeFrameRow.frame_id == job.frame_id,
                            )
                        )
                    )
                    .scalars()
                    .one()
                )
                assert row.kind == JobKind.INCIDENT.value
                assert row.version == "v2"
                assert len(row.fingerprint) == 64
                values = [entry["value"] for entry in row.references]
                assert "orders:28000" in values
                assert "offer_id" in values
        finally:
            await pool.dispose()

    _run(scenario())


def test_boundary_refuses_empty_identity() -> None:
    """Whitespace tenant or problem refuses typed with zero rows banked."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool)
            with pytest.raises(IntakeValidationError):
                await service.accept(IntakeRequest(tenant_id="   ", problem="orders:28000"))
            with pytest.raises(IntakeValidationError):
                await service.accept(IntakeRequest(tenant_id="t", problem="   "))
            assert await _counts(pool, "t") == (0, 0)
            assert await _counts(pool, "   ") == (0, 0)
        finally:
            await pool.dispose()

    _run(scenario())
