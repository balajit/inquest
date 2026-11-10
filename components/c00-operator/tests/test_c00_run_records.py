"""C00 durable run records: sweep plus clone resume from what started."""

from __future__ import annotations

import asyncio

from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.persistence.core.base import MetadataBase
from inquest.operator.persistence.stores import DbCloneRunStore, DbSweepRunStore
from inquest.operator.run_records import CloneRunRecord, SweepRunRecord


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


async def _setup(pool: EnginePool) -> None:
    async with pool.engine(DatabaseName.METADATA).begin() as conn:
        await conn.run_sync(MetadataBase.metadata.create_all)


def test_sweep_run_upsert_replay_and_interrupt() -> None:
    """Sweep rows replay by run_id and idempotency key; restart fails running."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            store = DbSweepRunStore(pool)
            record = SweepRunRecord(
                tenant_id="acme-billing",
                datasource_id="shopdb",
                run_id="run-1",
                configuration_key="cfg-1",
                idempotency_key="key-1",
            )
            assert await store.put(record) == record
            assert await store.get("run-1") == record
            assert await store.latest_for_datasource("acme-billing", "shopdb") == record
            assert await store.find_by_idempotency("acme-billing", "shopdb", "key-1") == record
            assert await store.find_by_idempotency("acme-billing", "shopdb", "") is None
            assert await store.find_by_idempotency("acme-billing", "other", "key-1") is None
            assert await store.mark_interrupted("acme-billing") == 1
            interrupted = await store.get("run-1")
            assert interrupted is not None and interrupted.state == "failed"
            assert interrupted.detail == "interrupted by restart"
            assert await store.mark_interrupted("acme-billing") == 0
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_clone_run_upsert_and_requeue() -> None:
    """Clone rows replay by run_id; restart moves cloning back to queued."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            store = DbCloneRunStore(pool)
            record = CloneRunRecord(
                tenant_id="acme-billing",
                repo_root="acme/shop",
                run_id="clone-1",
                remote_url="https://example.com/acme/shop.git",
                state="cloning",
            )
            assert await store.put(record) == record
            assert await store.get("clone-1") == record
            assert await store.latest_for_repo("acme-billing", "acme/shop") == record
            assert await store.requeue_cloning("acme-billing") == 1
            queued = await store.get("clone-1")
            assert queued is not None and queued.state == "queued"
            assert queued.attempt == 2
            assert await store.requeue_cloning("acme-billing") == 0
        finally:
            await pool.dispose()

    asyncio.run(scenario())
