"""Routing persistence tests. Same table for both engines, strategy apart."""

from __future__ import annotations

import asyncio

from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.routing.model import RepoHint, RoutingDecision
from inquest.routing.persistence.stores import DbRoutingDecisionStore


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


async def _setup(pool: EnginePool) -> None:
    async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
        await conn.run_sync(InvestigationsBase.metadata.create_all)


def _decision(
    strategy: str = "deterministic",
    turn_index: int = 0,
    investigation_id: str = "i",
    tenant_id: str = "t",
    hints: tuple[RepoHint, ...] | None = None,
    outcome: str = "ranked",
) -> RoutingDecision:
    return RoutingDecision(
        tenant_id=tenant_id,
        investigation_id=investigation_id,
        turn_index=turn_index,
        frame_id="frm_1",
        strategy=strategy,  # type: ignore[arg-type]
        model="test-model" if strategy == "llm" else "",
        inventory_digest="digest-1",
        outcome=outcome,  # type: ignore[arg-type]
        hints=hints
        if hints is not None
        else (RepoHint(repo_root="acme-shop", rank=1, reason="ref orders hit"),),
    )


def _run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


def test_record_round_trips_both_engines() -> None:
    """LLM and deterministic rows persist side by side with hints intact."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            store = DbRoutingDecisionStore(pool)
            await store.record(_decision("deterministic"))
            await store.record(_decision("llm"))
            fetched_llm = await store.get("t", "i", 0, "llm")
            assert fetched_llm is not None
            assert fetched_llm.strategy == "llm"
            assert fetched_llm.model == "test-model"
            assert fetched_llm.inventory_digest == "digest-1"
            assert fetched_llm.outcome == "ranked"
            assert [hint.repo_root for hint in fetched_llm.hints] == ["acme-shop"]
            fetched_det = await store.get("t", "i", 0, "deterministic")
            assert fetched_det is not None
            assert fetched_det.model == ""
            assert store is not None
        finally:
            await pool.dispose()

    _run(scenario())


def test_record_replays_same_engine_key() -> None:
    """Second write for the same engine returns the recorded hints."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            store = DbRoutingDecisionStore(pool)
            first = await store.record(_decision("llm"))
            second = await store.record(
                _decision(
                    "llm",
                    hints=(RepoHint(repo_root="other/repo", rank=1, reason="late"),),
                )
            )
            assert second == first
            assert [hint.repo_root for hint in second.hints] == ["acme-shop"]
        finally:
            await pool.dispose()

    _run(scenario())


def test_list_orders_by_turn_then_engine_and_scopes_tenant() -> None:
    """Investigation listing is turn-major, engine-minor, tenant-predicated."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            store = DbRoutingDecisionStore(pool)
            await store.record(_decision("llm", turn_index=1))
            await store.record(_decision("deterministic", turn_index=1))
            await store.record(_decision("deterministic", turn_index=0))
            await store.record(_decision("llm", turn_index=0, tenant_id="other"))
            rows = await store.list_for_investigation("t", "i")
            assert [(row.turn_index, row.strategy) for row in rows] == [
                (0, "deterministic"),
                (1, "deterministic"),
                (1, "llm"),
            ]
        finally:
            await pool.dispose()

    _run(scenario())
