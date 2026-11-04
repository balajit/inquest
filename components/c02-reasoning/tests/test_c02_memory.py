"""C02 slice-3 persistence tests: repositories, stores, migration SQL."""

from __future__ import annotations

import asyncio

import pytest
from alembic import command
from alembic.config import Config

from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.reasoning.model import (
    AgentAction,
    ClaimDraft,
    MemoryEntry,
    ProvabilityStatus,
    TurnRecord,
)
from inquest.reasoning.persistence.stores import DbClaimStore, DbMemoryStore, DbTurnStore


async def _pool() -> EnginePool:
    pool = EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )
    async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
        await conn.run_sync(InvestigationsBase.metadata.create_all)
    return pool


def _turn(turn_index: int = 0, tenant_id: str = "t") -> TurnRecord:
    return TurnRecord(
        tenant_id=tenant_id,
        investigation_id="i",
        turn_index=turn_index,
        frame_id="f",
        frame_version="v1",
        action=AgentAction.ABSTAIN,
        done=False,
        note="abstained",
        turn_key=f"i:{turn_index}",
    )


def test_turn_record_replay_and_tokens() -> None:
    """Record, replay by natural key, list in order, sum tokens."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            turns = DbTurnStore(pool)
            first = await turns.record(_turn(0))
            replay = await turns.record(_turn(0))
            assert replay == first
            second = TurnRecord(
                **{
                    **first.model_dump(),
                    "turn_index": 1,
                    "tokens_used": 40,
                    "turn_key": "i:1",
                }
            )
            await turns.record(second)
            listed = await turns.list_for_investigation("t", "i")
            assert [turn.turn_index for turn in listed] == [0, 1]
            assert await turns.tokens_for_investigation("t", "i") == 40
            assert await turns.list_for_investigation("other", "i") == []
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_memory_write_read_round_trip() -> None:
    """Upsert by key; reads stay tenant-scoped."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            memory = DbMemoryStore(pool)
            await memory.write(
                MemoryEntry(tenant_id="t", investigation_id="i", key="planner", payload="{}")
            )
            updated = MemoryEntry(
                tenant_id="t",
                investigation_id="i",
                key="planner",
                payload='{"v": 1}',
            )
            assert await memory.write(updated) == updated
            entries = await memory.read("t", "i")
            assert [entry.key for entry in entries] == ["planner"]
            assert entries[0].payload == '{"v": 1}'
            assert await memory.read("other", "i") == ()
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_claim_save_list_and_get() -> None:
    """Claims save per turn, list in order, fetch singly."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            claims = DbClaimStore(pool)
            first = ClaimDraft(
                tenant_id="t",
                investigation_id="i",
                statement="x broke",
                provability=ProvabilityStatus.CITED,
            )
            await claims.save(first, turn_index=0)
            assert await claims.get("t", "i", 0) == first
            assert await claims.get("t", "i", 1) is None
            second = ClaimDraft(
                tenant_id="t",
                investigation_id="i",
                statement="y broke",
                provability=ProvabilityStatus.PARTIAL,
            )
            await claims.save(second, turn_index=1)
            assert [c.statement for c in await claims.list_for_investigation("t", "i")] == [
                "x broke",
                "y broke",
            ]
            assert await claims.list_for_investigation("other", "i") == []
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_tenant_isolation_predicates() -> None:
    """Rows never cross tenants on list, get, or token sums."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            turns = DbTurnStore(pool)
            await turns.record(_turn(0, tenant_id="t"))
            await turns.record(_turn(0, tenant_id="other"))
            assert [t.tenant_id for t in await turns.list_for_investigation("t", "i")] == ["t"]
            assert await turns.get("t", "i", 0) is not None
            assert await turns.tokens_for_investigation("other", "i") == 0
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_migration_offline_creates_reasoning_tables(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Upgrade SQL creates the three reasoning tables with RLS; downgrade drops."""
    from pathlib import Path

    root = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "inquest"
        / "foundation"
        / "persistence"
        / "migrations"
        / "investigations"
    )
    monkeypatch.setenv("INQUEST_PERSISTENCE_METADATA_DSN", "postgresql://")
    monkeypatch.setenv("INQUEST_PERSISTENCE_INVESTIGATIONS_DSN", "postgresql://")
    cfg = Config()
    cfg.set_main_option("script_location", str(root))
    command.upgrade(cfg, "head", sql=True)
    upgrade_sql = capsys.readouterr().out.upper()
    assert "CREATE TABLE REASONING_TURN" in upgrade_sql
    assert "CREATE TABLE REASONING_MEMORY" in upgrade_sql
    assert "CREATE TABLE REASONING_CLAIM" in upgrade_sql
    assert "REASONING_TURN_TENANT_ISOLATION" in upgrade_sql
    assert "REASONING_MEMORY_TENANT_ISOLATION" in upgrade_sql
    assert "REASONING_CLAIM_TENANT_ISOLATION" in upgrade_sql
    assert "UQ_TURN_TENANT_INVESTIGATION_TURN" in upgrade_sql
    assert "UQ_MEMORY_TENANT_INVESTIGATION_KEY" in upgrade_sql
    assert "UQ_CLAIM_TENANT_INVESTIGATION_TURN" in upgrade_sql
    command.downgrade(cfg, "head:base", sql=True)
    downgrade_sql = capsys.readouterr().out.upper()
    assert "DROP TABLE REASONING_TURN" in downgrade_sql
    assert "DROP TABLE REASONING_MEMORY" in downgrade_sql
    assert "DROP TABLE REASONING_CLAIM" in downgrade_sql
