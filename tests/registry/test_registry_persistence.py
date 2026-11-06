"""Registry persistence tests: upsert, replay, tenant scoping. Synthetic only."""

from __future__ import annotations

import asyncio

from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.registry.assembly import onboard_repository
from inquest.registry.persistence.stores import DbRepositoryRegistryStore


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


async def _setup(pool: EnginePool) -> None:
    async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
        await conn.run_sync(InvestigationsBase.metadata.create_all)


def test_record_round_trips_capture() -> None:
    """Onboarded rows persist with connections, digests, and summary intact."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            store = DbRepositoryRegistryStore(pool)
            entry = onboard_repository(
                "t",
                "shop/checkout",
                "checkout",
                ("checkout-handler",),
                ("checkout",),
                "Takes payment for orders.",
                (),
                owns=("orders",),
                source_revision="abc123",
            )
            await store.record(entry)
            fetched = await store.get("t", "shop/checkout")
            assert fetched is not None
            assert fetched.summary == "Takes payment for orders."
            assert fetched.exposed_paths == ()
            assert fetched.inventory_digest == entry.inventory_digest
            assert fetched.registry_digest == entry.registry_digest
            assert fetched.source_revision == "abc123"
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_record_updates_same_key() -> None:
    """Second write for the same repo updates the capture in place."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            store = DbRepositoryRegistryStore(pool)
            first = onboard_repository("t", "shop/x", "x", ("x-service",), ("x",), "First.", ())
            await store.record(first)
            second = onboard_repository("t", "shop/x", "x", ("x-service",), ("x",), "Second.", ())
            await store.record(second)
            fetched = await store.get("t", "shop/x")
            assert fetched is not None
            assert fetched.summary == "Second."
            assert fetched.registry_digest == second.registry_digest
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_list_orders_by_repo_and_scopes_tenant() -> None:
    """Tenant listing is repo_root-major and never leaks across tenants."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            store = DbRepositoryRegistryStore(pool)
            await store.record(
                onboard_repository("t", "shop/b", "b", ("b-service",), ("b",), "Bee.", ())
            )
            await store.record(
                onboard_repository("t", "shop/a", "a", ("a-service",), ("a",), "Ay.", ())
            )
            await store.record(
                onboard_repository("other", "shop/a", "a", ("a-service",), ("a",), "Ay.", ())
            )
            rows = await store.list_for_tenant("t")
            assert [row.repo_root for row in rows] == ["shop/a", "shop/b"]
        finally:
            await pool.dispose()

    asyncio.run(scenario())
