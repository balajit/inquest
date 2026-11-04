"""C08 dispatch wiring tests: validated intent per accepted job, seam handoff."""

from __future__ import annotations

import asyncio

from sqlalchemy import func, select

from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.intake.model import (
    IntakeRequest,
    IntentTemplate,
    JobDisposition,
    JobKind,
)
from inquest.intake.persistence.models import IntakeJobRow
from inquest.intake.services import build_intake_accept_service
from inquest.profiles.dispatch import DispatchTarget
from inquest.profiles.model import ProfileStatus, SubjectRef, TenantProfile
from tests.doubles import AllowAllGrants, DenyAllGrants, PresetProfiles, ScriptedRunDispatch


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


async def _setup(pool: EnginePool) -> None:
    async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
        await conn.run_sync(InvestigationsBase.metadata.create_all)


def _profiles(*names: str) -> PresetProfiles:
    return PresetProfiles(
        *(
            TenantProfile(
                tenant_id="t",
                name=name,
                subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
                revision="rev-1",
                status=ProfileStatus.ACTIVE,
            )
            for name in names
        )
    )


def _run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


async def _intent_json(pool: EnginePool, tenant: str) -> dict[str, object]:
    async with pool.session(DatabaseName.INVESTIGATIONS) as session:
        row = (
            (await session.execute(select(IntakeJobRow).where(IntakeJobRow.tenant_id == tenant)))
            .scalars()
            .one()
        )
        assert row.dispatch_intent is not None
        return dict(row.dispatch_intent)


async def _job_count(pool: EnginePool) -> int:
    async with pool.session(DatabaseName.INVESTIGATIONS) as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(IntakeJobRow)
                    .where(IntakeJobRow.tenant_id == "t")
                )
            ).scalar_one()
        )


def test_kind_table_defaults_shape_intent() -> None:
    """Each kind maps to its action with target from the active profile."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            cases = [
                ("orders:28000 is missing", JobKind.INCIDENT, "probe.run"),
                ("what did i-abc123 conclude?", JobKind.LOOKUP, "run.lookup"),
                ("triage the frame", JobKind.META_INVESTIGATION, "investigate.run"),
            ]
            for problem, kind, action in cases:
                service = build_intake_accept_service(
                    pool, _profiles("checkout"), AllowAllGrants(), ScriptedRunDispatch()
                )
                job = await service.accept(IntakeRequest(tenant_id="t", problem=problem))
                assert job.kind is kind
                intent = await _intent_json(pool, "t")
                assert intent["action"] == action
                assert intent["capability"] == action
                async with pool.session(DatabaseName.INVESTIGATIONS) as session:
                    await session.execute(
                        IntakeJobRow.__table__.delete().where(IntakeJobRow.tenant_id == "t")
                    )
                    from inquest.intake.persistence.models import IntakeFrameRow

                    await session.execute(
                        IntakeFrameRow.__table__.delete().where(IntakeFrameRow.tenant_id == "t")
                    )
                    await session.commit()
        finally:
            await pool.dispose()

    _run(scenario())


def test_template_override_wins() -> None:
    """Caller template overrides action, target, capability, resource, and probe."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            run_dispatch = ScriptedRunDispatch()
            service = build_intake_accept_service(
                pool, _profiles("checkout"), AllowAllGrants(), run_dispatch
            )
            template = IntentTemplate(
                action="catalog.capture",
                target=DispatchTarget(datasource_id="shop", system="warehouse"),
                capability="catalog.read",
                resource="orders",
                probe="shop-db",
            )
            job = await service.accept(
                IntakeRequest(tenant_id="t", problem="orders:28000 is missing", intent=template)
            )
            assert job.disposition is JobDisposition.ACCEPTED
            intent = await _intent_json(pool, "t")
            assert intent["action"] == "catalog.capture"
            assert intent["target"] == {"datasource_id": "shop", "system": "warehouse"}
            assert intent["capability"] == "catalog.read"
            assert intent["resource"] == "orders"
            assert intent["probe"] == "shop-db"
            assert intent["dispatch_key"] == job.frame_id
            assert intent["tenant_id"] == "t"
            assert len(run_dispatch.submitted) == 1
            assert run_dispatch.submitted[0].dispatch_key == job.frame_id
        finally:
            await pool.dispose()

    _run(scenario())


def test_replay_returns_recorded_intent_without_second_row() -> None:
    """Resubmission replays the recorded job; one row, one seam submit."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            run_dispatch = ScriptedRunDispatch()
            service = build_intake_accept_service(
                pool, _profiles("checkout"), AllowAllGrants(), run_dispatch
            )
            first = await service.accept(IntakeRequest(tenant_id="t", problem="orders:28000"))
            second = await service.accept(IntakeRequest(tenant_id="t", problem="orders:28000"))
            assert first == second
            assert await _job_count(pool) == 1
            assert len(run_dispatch.submitted) == 1
        finally:
            await pool.dispose()

    _run(scenario())


def test_refusal_records_rejected_without_intent_or_submit() -> None:
    """Denied grants land rejected with a reason; nothing stored, nothing submitted."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            run_dispatch = ScriptedRunDispatch()
            service = build_intake_accept_service(
                pool, _profiles("checkout"), DenyAllGrants(), run_dispatch
            )
            job = await service.accept(IntakeRequest(tenant_id="t", problem="orders:28000"))
            assert job.disposition is JobDisposition.REJECTED
            assert "no_grant" in job.reason
            assert run_dispatch.submitted == []
            async with pool.session(DatabaseName.INVESTIGATIONS) as session:
                row = (
                    (
                        await session.execute(
                            select(IntakeJobRow).where(IntakeJobRow.tenant_id == "t")
                        )
                    )
                    .scalars()
                    .one()
                )
                assert row.dispatch_intent is None
        finally:
            await pool.dispose()

    _run(scenario())


def test_revalidate_after_grant_fix_updates_same_row() -> None:
    """A rejected job heals in place once grants permit; same job id."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            refused = build_intake_accept_service(
                pool, _profiles("checkout"), DenyAllGrants(), ScriptedRunDispatch()
            )
            rejected = await refused.accept(IntakeRequest(tenant_id="t", problem="orders:28000"))
            assert rejected.disposition is JobDisposition.REJECTED
            healed = build_intake_accept_service(
                pool, _profiles("checkout"), AllowAllGrants(), ScriptedRunDispatch()
            )
            accepted = await healed.accept(IntakeRequest(tenant_id="t", problem="orders:28000"))
            assert accepted.job_id == rejected.job_id
            assert accepted.disposition is JobDisposition.ACCEPTED
            intent = await _intent_json(pool, "t")
            assert intent["dispatch_key"] == accepted.frame_id
        finally:
            await pool.dispose()

    _run(scenario())


def test_default_profile_wins_over_first() -> None:
    """Default-then-first: the default profile serves when several are active."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = build_intake_accept_service(
                pool, _profiles("aaa", "default"), AllowAllGrants(), ScriptedRunDispatch()
            )
            await service.accept(IntakeRequest(tenant_id="t", problem="orders:28000"))
            intent = await _intent_json(pool, "t")
            assert intent["profile"] == "default"
        finally:
            await pool.dispose()

    _run(scenario())


def test_missing_profile_refuses() -> None:
    """No active profile refuses with a machine-readable reason."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = build_intake_accept_service(
                pool, PresetProfiles(), AllowAllGrants(), ScriptedRunDispatch()
            )
            job = await service.accept(IntakeRequest(tenant_id="t", problem="orders:28000"))
            assert job.disposition is JobDisposition.REJECTED
            assert "no_profile" in job.reason
        finally:
            await pool.dispose()

    _run(scenario())
