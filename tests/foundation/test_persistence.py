"""Unit tests for persistence base."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import inquest.intake.persistence.models  # noqa: F401
import inquest.operator.persistence.models  # noqa: F401
import inquest.profiles.persistence.models  # noqa: F401
import inquest.reasoning.persistence.models  # noqa: F401
import inquest.registry.persistence.models  # noqa: F401
import inquest.routing.persistence.models  # noqa: F401
import inquest.runtime.persistence.models  # noqa: F401
from inquest.foundation.persistence import (
    SET_TENANT_SQL,
    DatabaseName,
    EnginePool,
    InvestigationsBase,
    InvestigationsOutbox,
    MetadataBase,
    MetadataOutbox,
    OutboxEnvelope,
    PersistenceConfig,
    get_pool,
    init_pool,
    reset_pool,
    set_tenant,
)
from inquest.foundation.resiliency import NotConfiguredError


@pytest.fixture(autouse=True)
def _clean_pool() -> Iterator[None]:
    reset_pool()
    yield
    reset_pool()


def _config() -> PersistenceConfig:
    return PersistenceConfig(
        metadata_dsn=SecretStr("sqlite+aiosqlite:///:memory:"),
        investigations_dsn=SecretStr("sqlite+aiosqlite:///:memory:"),
        pool_size=2,
    )


def test_bases_split_chains() -> None:
    """Each Base carries its own tables: outbox plus owned component tables."""
    assert set(MetadataBase.metadata.tables) == {
        "outbox",
        "tenant_profile",
        "capability_grant",
        "probe_definition",
        "probe_run",
        "dispatch_intent",
        "advisory_input",
        "operator",
        "tenant",
        "inquest_user",
        "tenant_membership",
        "operator_record",
        "application_profile",
        "tenant_credential",
        "tenant_key",
        "operator_secret",
        "operator_key",
        "profile_change",
        "profile_repo_candidate",
        "tenant_datasource",
        "datasource_sweep_run",
        "repo_clone_run",
    }
    assert set(InvestigationsBase.metadata.tables) == {
        "outbox",
        "datasource_catalog_snapshot",
        "datasource_signals",
        "datasource_table_stats",
        "datasource_table_failure",
        "diagnostic_query_bank",
        "config_snapshot",
        "reasoning_turn",
        "reasoning_memory",
        "reasoning_claim",
        "intake_frame",
        "intake_job",
        "routing_decision",
        "repository_registry",
    }
    assert MetadataBase.metadata is not InvestigationsBase.metadata
    assert MetadataOutbox.__tablename__ == InvestigationsOutbox.__tablename__ == "outbox"


def test_outbox_unique_tenant_key() -> None:
    """The tenant outbox-key constraint exists on both tables."""
    for base in (MetadataBase, InvestigationsBase):
        table = base.metadata.tables["outbox"]
        assert "uq_outbox_tenant_outbox" in {c.name for c in table.constraints}


def test_envelope_is_frozen_and_tenant_scoped() -> None:
    """Envelope validates; tenant and key are required."""
    envelope = OutboxEnvelope(tenant_id="t-1", outbox_key="k-1", topic="probe.done")
    assert envelope.payload == {}
    with pytest.raises(ValidationError):
        OutboxEnvelope(tenant_id="", outbox_key="k", topic="t")


def test_pool_requires_bootstrap() -> None:
    """Borrowing before init_pool fails closed with a typed error."""
    with pytest.raises(NotConfiguredError):
        get_pool()


def test_init_pool_registers_process_pool() -> None:
    """init_pool wires both engines and get_pool returns them."""
    pool = init_pool(_config())
    assert get_pool() is pool
    assert pool.engine(DatabaseName.METADATA) is pool.engine(DatabaseName.METADATA)
    assert pool.engine(DatabaseName.METADATA) is not pool.engine(DatabaseName.INVESTIGATIONS)


@pytest_asyncio.fixture
async def _pool() -> AsyncIterator[EnginePool]:
    pool = EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )
    async with pool.engine(DatabaseName.METADATA).begin() as conn:
        await conn.run_sync(MetadataBase.metadata.create_all)
    async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
        await conn.run_sync(InvestigationsBase.metadata.create_all)
    yield pool
    await pool.dispose()


@pytest.mark.asyncio
async def test_outbox_round_trip(_pool: EnginePool) -> None:
    """A row written through a pooled session reads back with a timestamp."""
    async with _pool.session(DatabaseName.METADATA) as session:
        session.add(MetadataOutbox(tenant_id="t-1", outbox_key="k-1", topic="t", payload={"a": 1}))
        await session.commit()
        row = (await session.execute(select(func.count()).select_from(MetadataOutbox))).scalar()
        assert row == 1


@pytest.mark.asyncio
async def test_set_tenant_skips_non_postgres(_pool: EnginePool) -> None:
    """RLS guard is a no-op on sqlite and exact SQL on Postgres."""
    assert "app.tenant_id" in SET_TENANT_SQL
    async with _pool.session(DatabaseName.METADATA) as session:
        await set_tenant(session, "t-1")


def _chain_config(chain: str, monkeypatch: pytest.MonkeyPatch) -> Config:
    """Point Alembic at one chain with a connectionless Postgres URL."""
    root = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "inquest"
        / "foundation"
        / "persistence"
        / "migrations"
        / chain
    )
    monkeypatch.setenv("INQUEST_PERSISTENCE_METADATA_DSN", "postgresql://")
    monkeypatch.setenv("INQUEST_PERSISTENCE_INVESTIGATIONS_DSN", "postgresql://")
    cfg = Config()
    cfg.set_main_option("script_location", str(root))
    return cfg


@pytest.mark.parametrize("chain", ["metadata", "investigations"])
def test_migration_chain_configs_resolve_both_roots(
    chain: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both chains resolve to a script root with env plus versions."""
    from inquest.foundation.persistence.migration import chain_config

    cfg = chain_config(chain)
    root = Path(cfg.get_main_option("script_location") or "")
    assert (root / "env.py").is_file()
    assert list((root / "versions").glob("*.py"))
    with pytest.raises(ValueError, match="unknown migration chain"):
        chain_config("ghost")


@pytest.mark.parametrize("chain", ["metadata", "investigations"])
def test_migration_chain_offline_round_trip(
    chain: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Both chains render upgrade and downgrade SQL with RLS and NOT NULL."""
    cfg = _chain_config(chain, monkeypatch)
    command.upgrade(cfg, "head", sql=True)
    upgrade_sql = capsys.readouterr().out.upper()
    assert "CREATE TABLE OUTBOX" in upgrade_sql
    assert "CREATED_AT TIMESTAMP WITH TIME ZONE DEFAULT NOW() NOT NULL" in upgrade_sql
    assert "ENABLE ROW LEVEL SECURITY" in upgrade_sql
    assert "CREATE POLICY OUTBOX_TENANT_ISOLATION" in upgrade_sql
    assert "CURRENT_SETTING('APP.TENANT_ID'" in upgrade_sql
    command.downgrade(cfg, "head:base", sql=True)
    downgrade_sql = capsys.readouterr().out.upper()
    assert "DROP POLICY" in downgrade_sql and "OUTBOX_TENANT_ISOLATION" in downgrade_sql
    assert "DISABLE ROW LEVEL SECURITY" in downgrade_sql
    assert "DROP TABLE OUTBOX" in downgrade_sql
    if chain == "investigations":
        assert "CREATE TABLE INTAKE_FRAME" in upgrade_sql
        assert "CREATE TABLE INTAKE_JOB" in upgrade_sql
        assert "CREATE POLICY INTAKE_FRAME_TENANT_ISOLATION" in upgrade_sql
        assert "CREATE POLICY INTAKE_JOB_TENANT_ISOLATION" in upgrade_sql
        assert "CREATE TABLE DATASOURCE_SIGNALS" in upgrade_sql
        assert "CREATE POLICY DATASOURCE_SIGNALS_TENANT_ISOLATION" in upgrade_sql
        assert "RENAME COLUMN IDEMPOTENCY_KEY TO SUBMISSION_KEY" in upgrade_sql
        assert "RENAME COLUMN IDEMPOTENCY_KEY TO TURN_KEY" in upgrade_sql
        assert "RENAME COLUMN IDEMPOTENCY_KEY TO OUTBOX_KEY" in upgrade_sql
        assert "DROP TABLE INTAKE_JOB" in downgrade_sql
        assert "DROP TABLE INTAKE_FRAME" in downgrade_sql
        assert "CREATE TABLE DATASOURCE_TABLE_STATS" in upgrade_sql
        assert "CREATE POLICY DATASOURCE_TABLE_STATS_TENANT_ISOLATION" in upgrade_sql
        assert "ADD COLUMN WINDOWS" in upgrade_sql
        assert "ADD COLUMN TREND_OUTCOMES" in upgrade_sql
        assert "DROP TABLE DATASOURCE_TABLE_STATS" in downgrade_sql
        assert "ADD COLUMN KIND" in upgrade_sql
        assert "ADD COLUMN PROVIDES" in upgrade_sql
        assert "CREATE TABLE DATASOURCE_TABLE_FAILURE" in upgrade_sql
        assert "CREATE POLICY DATASOURCE_TABLE_FAILURE_TENANT_ISOLATION" in upgrade_sql
        assert "DROP TABLE DATASOURCE_TABLE_FAILURE" in downgrade_sql
        assert "CREATE TABLE CONFIG_SNAPSHOT" in upgrade_sql
        assert "CREATE POLICY CONFIG_SNAPSHOT_TENANT_ISOLATION" in upgrade_sql
        assert "DROP TABLE CONFIG_SNAPSHOT" in downgrade_sql
        assert "ADD COLUMN CLASSIFICATION" in upgrade_sql
        assert "DROP COLUMN CLASSIFICATION" in downgrade_sql
    if chain == "metadata":
        assert "ADD COLUMN STATS_POLLING_DISABLED" in upgrade_sql
        assert "CREATE TABLE DATASOURCE_SWEEP_RUN" in upgrade_sql
        assert "CREATE TABLE REPO_CLONE_RUN" in upgrade_sql
        assert "DROP TABLE REPO_CLONE_RUN" in downgrade_sql
        assert "DROP TABLE DATASOURCE_SWEEP_RUN" in downgrade_sql
        assert "ADD COLUMN FAILED_TABLES" in upgrade_sql


@pytest.mark.asyncio
async def test_postgres_tenant_isolation_live(monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end RLS on a real PostgreSQL; skipped without a test DSN."""
    dsn = os.environ.get("INQUEST_TEST_POSTGRES_DSN")
    if dsn is None:
        pytest.skip("set INQUEST_TEST_POSTGRES_DSN to exercise live RLS")
    cfg = _chain_config("metadata", monkeypatch)
    monkeypatch.setenv("INQUEST_PERSISTENCE_METADATA_DSN", dsn)
    await asyncio.to_thread(command.upgrade, cfg, "head")
    engine = create_async_engine(dsn)
    try:
        maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        async def _count(session: AsyncSession) -> int:
            result = await session.execute(select(func.count()).select_from(MetadataOutbox))
            return int(result.scalar() or 0)

        async with maker() as session:
            await set_tenant(session, "live-t-1")
            session.add(
                MetadataOutbox(tenant_id="live-t-1", outbox_key="k-1", topic="t", payload={})
            )
            await session.commit()
        async with maker() as session:
            await set_tenant(session, "live-t-2")
            assert await _count(session) == 0
            session.add(
                MetadataOutbox(tenant_id="live-t-2", outbox_key="k-1", topic="t", payload={})
            )
            await session.commit()
        async with maker() as session:
            await set_tenant(session, "live-t-1")
            assert await _count(session) == 1
            rows = (await session.execute(select(MetadataOutbox.tenant_id))).scalars().all()
            assert rows == ["live-t-1"]
        async with maker() as session:
            await set_tenant(session, "live-t-1")
            session.add(
                MetadataOutbox(tenant_id="live-t-2", outbox_key="k-2", topic="t", payload={})
            )
            with pytest.raises(IntegrityError):
                await session.commit()
    finally:
        await asyncio.to_thread(command.downgrade, cfg, "base")
        await engine.dispose()


def test_compare_metadata_reports_missing_tables_and_columns() -> None:
    """Pure comparator names absent tables and absent columns, nothing else."""
    from inquest.foundation.persistence.migration import compare_metadata

    model = {"orders": ["id", "status"], "ghost": ["id"]}
    assert compare_metadata({"orders": ["id", "status"], "ghost": ["id"]}, model) == []
    assert compare_metadata({}, model) == [
        "table orders absent in database",
        "table ghost absent in database",
    ]
    assert compare_metadata({"orders": ["id"], "ghost": ["id"]}, model) == [
        "table orders missing column(s) status in database"
    ]
    assert compare_metadata({"orders": ["id", "status"], "legacy": ["x"]}, model) == [
        "table ghost absent in database"
    ]


def test_describe_drift_silent_on_fresh_estate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No version stamp and no tables means a fresh estate: nothing to warn about."""

    async def scenario() -> None:
        from inquest.foundation.persistence import EnginePool
        from inquest.foundation.persistence.migration import describe_drift

        meta = tmp_path / "meta.db"
        inv = tmp_path / "inv.db"
        pool = EnginePool(
            metadata_dsn=f"sqlite+aiosqlite:///{meta}",
            investigations_dsn=f"sqlite+aiosqlite:///{inv}",
        )
        try:
            assert await describe_drift(pool) == []
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_describe_drift_names_pending_revisions_and_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A behind stamp plus missing tables reads as pending revisions and gaps."""

    async def scenario() -> None:
        from inquest.foundation.persistence import EnginePool
        from inquest.foundation.persistence.migration import (
            chain_config,
            describe_drift,
        )

        inv = tmp_path / "inv.db"
        monkeypatch.setenv("INQUEST_PERSISTENCE_INVESTIGATIONS_DSN", f"sqlite+aiosqlite:///{inv}")
        await asyncio.to_thread(command.stamp, chain_config("investigations"), "0017")
        pool = EnginePool(
            metadata_dsn=f"sqlite+aiosqlite:///{tmp_path / 'meta.db'}",
            investigations_dsn=f"sqlite+aiosqlite:///{inv}",
        )
        try:
            lines = await describe_drift(pool)
        finally:
            await pool.dispose()
        pending = [line for line in lines if "pending" in line]
        assert len(pending) == 1
        assert "stamped at 0017" in pending[0]
        assert "0018, 0019, 0020" in pending[0]
        assert any("config_snapshot absent in database" in line for line in lines)

    asyncio.run(scenario())
