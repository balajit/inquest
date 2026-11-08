"""C00 candidate persistence: enumerate, select, claim, advance, cascade."""

from __future__ import annotations

import asyncio

from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.persistence.core.base import MetadataBase
from inquest.operator.applications import ApplicationProfile
from inquest.operator.model import Tenant
from inquest.operator.persistence.repositories import (
    ApplicationRepository,
    CandidateRepository,
)
from inquest.operator.persistence.stores import (
    DbApplicationStore,
    DbCandidateStore,
    DbTenantStore,
)


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


async def _setup(pool: EnginePool) -> None:
    async with pool.engine(DatabaseName.METADATA).begin() as conn:
        await conn.run_sync(MetadataBase.metadata.create_all)


def test_candidate_enumerate_select_claim_advance() -> None:
    """Upsert seeds known rows; selection and stages move forward only."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            async with pool.session(DatabaseName.METADATA) as session:
                apps = ApplicationRepository(session)
                await apps.put(ApplicationProfile(tenant_id="acme-billing", name="shop"))
                await session.commit()
                candidates = CandidateRepository(session)
                counts = await candidates.upsert_known(
                    "acme-billing",
                    "shop",
                    "acme",
                    (
                        ("acme/shop", "acme/shop", "r-1"),
                        ("acme/old", "acme/old", "r-2"),
                    ),
                )
                assert counts == {"known": 2, "new": 2, "stale": 0}
                await session.commit()
                rows = await candidates.list_for_profile("acme-billing", "shop")
                assert [row.repo_root for row in rows] == ["acme/old", "acme/shop"]
                assert all(row.stage == "known" and not row.selected for row in rows)
                assert await candidates.list_for_profile("acme-billing", "ghost") == []

                assert await candidates.upsert_known(
                    "acme-billing",
                    "ghost",
                    "acme",
                    (("acme/shop", "acme/shop", "r-1"),),
                ) == {"known": 0, "new": 0, "stale": 0}

                assert (
                    await candidates.set_selected(
                        "acme-billing", "shop", ("acme/shop",), None, True
                    )
                    == 1
                )
                assert (
                    await candidates.set_selected(
                        "acme-billing", "shop", ("acme/shop",), None, True
                    )
                    == 0
                )
                claimed = await candidates.claim_for_run("acme-billing", "shop", None)
                assert [row.repo_root for row in claimed] == ["acme/shop"]
                assert all(row.stage == "queued" for row in claimed)

                assert await candidates.set_selected("acme-billing", "shop", None, None, True) == 1
                rows = await candidates.list_for_profile("acme-billing", "shop")
                selected = {row.repo_root: row for row in rows if row.selected}
                assert set(selected) == {"acme/shop", "acme/old"}

                assert (
                    await candidates.advance_stage(
                        "acme-billing",
                        "shop",
                        "acme/shop",
                        "done",
                        outcome="captured",
                    )
                    is True
                )
                assert (
                    await candidates.advance_stage("acme-billing", "shop", "acme/missing", "done")
                    is False
                )

                counts = await candidates.upsert_known(
                    "acme-billing",
                    "shop",
                    "acme",
                    (("acme/shop", "acme/Shop", "r-1"),),
                )
                assert counts == {"known": 1, "new": 0, "stale": 1}
                rows = await candidates.list_for_profile("acme-billing", "shop")
                by_root = {row.repo_root: row for row in rows}
                assert by_root["acme/old"].stage == "stale"
                assert by_root["acme/old"].selected is True
                assert by_root["acme/shop"].display_root == "acme/Shop"
                await session.commit()

                assert await candidates.delete_for_org("acme-billing", "shop", "other") == 0
                assert await candidates.delete_for_org("acme-billing", "shop", "acme") == 2
                assert await candidates.list_for_profile("acme-billing", "shop") == []
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_candidate_cascade_dies_with_profile() -> None:
    """Deleting the profile removes candidates; registry rows are separate."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            async with pool.session(DatabaseName.METADATA) as session:
                apps = ApplicationRepository(session)
                await apps.put(ApplicationProfile(tenant_id="acme-billing", name="shop"))
                await session.commit()
                candidates = CandidateRepository(session)
                await candidates.upsert_known(
                    "acme-billing",
                    "shop",
                    "acme",
                    (("acme/shop", "acme/shop", "r-1"),),
                )
                await session.commit()
                assert len(await candidates.list_for_profile("acme-billing", "shop")) == 1
                assert await apps.delete("acme-billing", "shop") is True
                await session.commit()
                assert await candidates.list_for_profile("acme-billing", "shop") == []
                assert await candidates.delete_for_profile("acme-billing", "ghost") == 0
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_candidate_store_round_trips() -> None:
    """DbCandidateStore sessions commit; port contract holds on sqlite."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            await DbTenantStore(pool).create(Tenant(tenant_id="acme-store", operator_id="op-1"))
            await DbApplicationStore(pool).put(
                ApplicationProfile(tenant_id="acme-store", name="shop")
            )
            store = DbCandidateStore(pool)
            counts = await store.upsert_known(
                "acme-store",
                "shop",
                "acme",
                (("acme/shop", "acme/Shop", "r-1"),),
            )
            assert counts == {"known": 1, "new": 1, "stale": 0}
            assert [
                row.repo_root for row in await store.list_for_profile("acme-store", "shop")
            ] == ["acme/shop"]
            assert await store.set_selected("acme-store", "shop", None, None, True) == 1
            claimed = await store.claim_for_run("acme-store", "shop", None)
            assert [row.stage for row in claimed] == ["queued"]
            assert await store.advance_stage(
                "acme-store", "shop", "acme/shop", "done", outcome="captured"
            )
            assert await store.advance_stage("acme-store", "shop", "acme/missing", "done") is False
            assert await store.delete_for_org("acme-store", "shop", "other") == 0
            assert await store.delete_for_profile("acme-store", "ghost") == 0
            assert await store.delete_for_org("acme-store", "shop", "acme") == 1
            assert await store.list_for_profile("acme-store", "shop") == []
        finally:
            await pool.dispose()

    asyncio.run(scenario())
