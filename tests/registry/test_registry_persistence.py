"""Registry persistence tests: upsert, replay, tenant scoping. Synthetic only."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.registry.assembly import onboard_repository
from inquest.registry.persistence.models import RepositoryRegistryRow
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


def test_legacy_row_without_kind_grandfathers_service() -> None:
    """A row predating the kind column reads back service iff services are set."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            async with pool.session(DatabaseName.INVESTIGATIONS) as session:
                session.add(
                    RepositoryRegistryRow(
                        tenant_id="t",
                        repo_root="shop/legacy",
                        name="legacy",
                        services=["legacy-service"],
                        external_services=[],
                        datasources=[],
                        owns=[],
                        aliases=[],
                        exposed_paths=[],
                    )
                )
                await session.commit()
            store = DbRepositoryRegistryStore(pool)
            rows = await store.list_for_tenant("t")
            assert [row.repo_root for row in rows] == ["shop/legacy"]
            fetched = await store.get("t", "shop/legacy")
            assert fetched is not None
            assert fetched.kind == "service"
            assert fetched.services == ("legacy-service",)
            assert fetched.datasources == ()
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_record_round_trips_datasource_schemas_and_ignores() -> None:
    """Datasource mappings and explicit ignores persist per repo."""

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
                datasource_schemas={"billing": ["public", "private"]},
                ignored_findings=("unbound-datasource",),
            )
            await store.record(entry)
            fetched = await store.get("t", "shop/checkout")
            assert fetched is not None
            assert fetched.datasource_schemas == {"billing": ["private", "public"]}
            assert fetched.ignored_findings == ("unbound-datasource",)
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_record_rejects_blank_datasource_mapping() -> None:
    """Blank datasource ids or schemas fail closed at write time."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            store = DbRepositoryRegistryStore(pool)
            with pytest.raises(ValidationError):
                await store.record(
                    onboard_repository(
                        "t",
                        "shop/bad",
                        "bad",
                        ("svc",),
                        ("db",),
                        "",
                        (),
                        datasource_schemas={"": ["public"]},
                    )
                )
        finally:
            await pool.dispose()

    asyncio.run(scenario())
