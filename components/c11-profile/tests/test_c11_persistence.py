"""C11 persistence tests: row round-trips, migration SQL, and live RLS."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from inquest.foundation.persistence import DatabaseName, EnginePool, MetadataBase, set_tenant
from inquest.profiles import (
    AdvisoryInput,
    AdvisoryKind,
    DispatchIntent,
    DispatchTarget,
    Grant,
    ProbeDefinition,
    ProbeResult,
    ProbeStatus,
    ProfileStatus,
    SubjectRef,
    TenantProfile,
    VocabularyLocation,
    VocabularyTerm,
    transition_profile,
)
from inquest.profiles.persistence.models import TenantProfileRow
from inquest.profiles.persistence.repositories import (
    AdvisoryRepository,
    DispatchIntentRepository,
    GrantRepository,
    ProbeDefinitionRepository,
    ProbeRunRepository,
    TenantProfileRepository,
)


def _profile(**overrides: object) -> TenantProfile:
    fields: dict[str, object] = {
        "tenant_id": "t-1",
        "name": "checkout",
        "subjects": (SubjectRef(datasource_id="shop", system="catalog"),),
        "revision": "rev-1",
    }
    fields.update(overrides)
    return TenantProfile(**fields)  # type: ignore[arg-type]


@pytest_asyncio.fixture
async def _pool() -> AsyncIterator[EnginePool]:
    pool = EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )
    async with pool.engine(DatabaseName.METADATA).begin() as conn:
        await conn.run_sync(MetadataBase.metadata.create_all)
    yield pool
    await pool.dispose()


def _now() -> datetime:
    return datetime.now(UTC)


@pytest.mark.asyncio
async def test_profile_round_trip(_pool: EnginePool) -> None:
    """Profiles upsert by key and read back with timezone-aware timestamps."""
    async with _pool.session(DatabaseName.METADATA) as session:
        repo = TenantProfileRepository(session)
        stored = await repo.put(_profile())
        assert stored.status is ProfileStatus.DRAFT
        await repo.put(transition_profile(stored, ProfileStatus.ACTIVE))
        await session.commit()
    async with _pool.session(DatabaseName.METADATA) as session:
        repo = TenantProfileRepository(session)
        found = await repo.get("t-1", "checkout")
        assert found is not None
        assert found.status is ProfileStatus.ACTIVE
        assert found.subjects[0].datasource_id == "shop"
        assert found.revision == "rev-1"
        assert await repo.get("t-1", "missing") is None
        assert [p.name for p in await repo.list_for_tenant("t-1")] == ["checkout"]
        assert await repo.list_for_tenant("t-2") == []


@pytest.mark.asyncio
async def test_profile_vocabulary_round_trip(_pool: EnginePool) -> None:
    """Frozen vocabulary terms survive put and get; absent maps to empty."""
    terms = (
        VocabularyTerm(
            name="offer_id",
            aliases=("offerId",),
            locations=(
                VocabularyLocation(
                    location_kind="table_column",
                    ref="orders.offer_id",
                    datasource_id="shop",
                ),
            ),
            provenance="run-1 svc/a.py",
        ),
    )
    async with _pool.session(DatabaseName.METADATA) as session:
        repo = TenantProfileRepository(session)
        await repo.put(_profile(vocabulary=terms))
        await repo.put(_profile(name="bare", revision="rev-1"))
        await session.commit()
    async with _pool.session(DatabaseName.METADATA) as session:
        repo = TenantProfileRepository(session)
        found = await repo.get("t-1", "checkout")
        assert found is not None
        assert found.vocabulary == terms
        bare = await repo.get("t-1", "bare")
        assert bare is not None
        assert bare.vocabulary == ()


@pytest.mark.asyncio
async def test_grant_round_trip(_pool: EnginePool) -> None:
    """Grants append and list back with validity windows intact."""
    async with _pool.session(DatabaseName.METADATA) as session:
        repo = GrantRepository(session)
        await repo.issue(
            Grant(
                tenant_id="t-1",
                capability="code.read",
                datasource_id="shop",
                resource="*",
                valid_from=_now(),
            )
        )
        await session.commit()
    async with _pool.session(DatabaseName.METADATA) as session:
        grants = await GrantRepository(session).list_for_tenant("t-1")
        assert len(grants) == 1
        assert grants[0].resource == "*"
        assert grants[0].valid_from is not None and grants[0].valid_from.tzinfo is not None
        assert await GrantRepository(session).list_for_tenant("t-2") == []


@pytest.mark.asyncio
async def test_probe_definition_and_run_round_trip(_pool: EnginePool) -> None:
    """Definitions upsert by name; runs append in order."""
    definition = ProbeDefinition(
        name="shop-db", datasource_id="shop", system="catalog", parameters={"table": "product"}
    )
    async with _pool.session(DatabaseName.METADATA) as session:
        definitions = ProbeDefinitionRepository(session)
        await definitions.put(definition, "t-1")
        runs = ProbeRunRepository(session)
        await runs.record(
            "t-1",
            ProbeResult(
                probe="shop-db", status=ProbeStatus.PASS, observed_at=_now(), latency_ms=12
            ),
        )
        await session.commit()
    async with _pool.session(DatabaseName.METADATA) as session:
        found = await ProbeDefinitionRepository(session).get("t-1", "shop-db")
        assert found is not None
        assert found.parameters == {"table": "product"}
        recorded = await ProbeRunRepository(session).list_for("t-1", "shop-db")
        assert [r.status for r in recorded] == [ProbeStatus.PASS]
        assert recorded[0].observed_at.tzinfo is not None


@pytest.mark.asyncio
async def test_intent_replay_and_advisory_round_trip(_pool: EnginePool) -> None:
    """Intents dedupe on idempotency keys; advisories attach in order."""
    intent = DispatchIntent(
        tenant_id="t-1",
        name="nightly",
        profile="checkout",
        action="probe.run",
        target=DispatchTarget(datasource_id="shop", system="catalog"),
        capability="probe.execute",
        resource="catalog",
        dispatch_key="k-1",
    )
    advisory = AdvisoryInput(
        tenant_id="t-1",
        profile="checkout",
        kind=AdvisoryKind.NOTE,
        title="Freeze",
        body="No deploys.",
    )
    async with _pool.session(DatabaseName.METADATA) as session:
        intents = DispatchIntentRepository(session)
        assert await intents.put(intent) == intent
        assert await intents.put(intent) == intent
        assert await intents.get("t-1", "k-1") == intent
        assert await intents.get("t-1", "other") is None
        advisories = AdvisoryRepository(session)
        await advisories.attach(advisory)
        await session.commit()
    async with _pool.session(DatabaseName.METADATA) as session:
        assert len(await AdvisoryRepository(session).list_for("t-1", "checkout")) == 1


def _chain_config(monkeypatch: pytest.MonkeyPatch) -> Config:
    """Point Alembic at the metadata chain with a connectionless Postgres URL."""
    root = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "inquest"
        / "foundation"
        / "persistence"
        / "migrations"
        / "metadata"
    )
    monkeypatch.setenv("INQUEST_PERSISTENCE_METADATA_DSN", "postgresql://")
    monkeypatch.setenv("INQUEST_PERSISTENCE_INVESTIGATIONS_DSN", "postgresql://")
    cfg = Config()
    cfg.set_main_option("script_location", str(root))
    return cfg


def test_migration_offline_renders_c11_tables(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Upgrade SQL creates the six C11 tables with RLS; downgrade drops them."""
    cfg = _chain_config(monkeypatch)
    command.upgrade(cfg, "head", sql=True)
    upgrade_sql = capsys.readouterr().out.upper()
    for table in (
        "TENANT_PROFILE",
        "CAPABILITY_GRANT",
        "PROBE_DEFINITION",
        "PROBE_RUN",
        "DISPATCH_INTENT",
        "ADVISORY_INPUT",
    ):
        assert f"CREATE TABLE {table}" in upgrade_sql
        assert f"{table}_TENANT_ISOLATION" in upgrade_sql
    assert "UQ_PROFILE_TENANT_NAME" in upgrade_sql
    assert "UQ_INTENT_TENANT_KEY" in upgrade_sql
    assert "ADD COLUMN VOCABULARY" in upgrade_sql
    command.downgrade(cfg, "head:base", sql=True)
    downgrade_sql = capsys.readouterr().out.upper()
    for table in ("ADVISORY_INPUT", "DISPATCH_INTENT", "PROBE_RUN"):
        assert f"DROP TABLE {table}" in downgrade_sql
    assert "DROP COLUMN VOCABULARY" in downgrade_sql


@pytest.mark.asyncio
async def test_tenant_isolation_live(monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end RLS on the profiles table; skipped without a test DSN."""
    dsn = os.environ.get("INQUEST_TEST_POSTGRES_DSN")
    if dsn is None:
        pytest.skip("set INQUEST_TEST_POSTGRES_DSN to exercise live RLS")
    cfg = _chain_config(monkeypatch)
    monkeypatch.setenv("INQUEST_PERSISTENCE_METADATA_DSN", dsn)
    await asyncio.to_thread(command.upgrade, cfg, "head")
    engine = create_async_engine(dsn)
    try:
        maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        async def _names(session: AsyncSession) -> list[str]:
            rows = await session.execute(select(TenantProfileRow.name))
            return list(rows.scalars().all())

        async with maker() as session:
            await set_tenant(session, "live-t-1")
            session.add(
                TenantProfileRow(
                    tenant_id="live-t-1",
                    name="checkout",
                    subjects=[],
                    exclusions=[],
                    revision="rev-1",
                    status="active",
                )
            )
            await session.commit()
        async with maker() as session:
            await set_tenant(session, "live-t-2")
            assert await _names(session) == []
            session.add(
                TenantProfileRow(
                    tenant_id="live-t-2",
                    name="other",
                    subjects=[],
                    exclusions=[],
                    revision="rev-1",
                    status="active",
                )
            )
            await session.commit()
        async with maker() as session:
            await set_tenant(session, "live-t-1")
            assert await _names(session) == ["checkout"]
            session.add(
                TenantProfileRow(
                    tenant_id="live-t-2",
                    name="sneaky",
                    subjects=[],
                    exclusions=[],
                    revision="rev-1",
                    status="active",
                )
            )
            with pytest.raises((DBAPIError, IntegrityError)):
                await session.commit()
    finally:
        await asyncio.to_thread(command.downgrade, cfg, "base")
        await engine.dispose()
