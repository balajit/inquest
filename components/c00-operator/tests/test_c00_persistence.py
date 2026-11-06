"""C00 persistence tests: tenants, users, memberships round-trip on sqlite."""

from __future__ import annotations

import asyncio

from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.persistence.core.base import MetadataBase
from inquest.operator.model import Membership, OperatorUser, Tenant, derive_standing
from inquest.operator.persistence.stores import (
    DbMembershipStore,
    DbTenantStore,
    DbUserStore,
)


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


async def _setup(pool: EnginePool) -> None:
    async with pool.engine(DatabaseName.METADATA).begin() as conn:
        await conn.run_sync(MetadataBase.metadata.create_all)


def test_tenant_create_replays_and_archives() -> None:
    """Creation is idempotent; archival is forward-only and explicit."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            store = DbTenantStore(pool)
            first = await store.create(Tenant(tenant_id="acme-billing"))
            assert (await store.get("acme-billing")) == first
            assert (await store.create(Tenant(tenant_id="acme-billing"))) == first
            assert (await store.get("acme-missing")) is None
            archived = await store.archive("acme-billing")
            assert archived is not None and archived.status == "archived"
            assert (await store.archive("acme-missing")) is None
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_membership_grant_moves_default_and_revokes() -> None:
    """Grants record reasons; new defaults move; revocation suspends visibly."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            users = DbUserStore(pool)
            memberships = DbMembershipStore(pool)
            await users.ensure(OperatorUser(user_id="u-1"))
            assert (await users.get("u-1")) is not None
            assert (await users.get("u-9")) is None
            await memberships.grant(
                Membership(
                    tenant_id="acme-a",
                    user_id="u-1",
                    granted_by="root",
                    reason="first team",
                    is_default=True,
                )
            )
            await memberships.grant(
                Membership(
                    tenant_id="acme-b",
                    user_id="u-1",
                    granted_by="root",
                    reason="moved teams",
                    is_default=True,
                )
            )
            rows = await memberships.list_for_user("u-1")
            assert [row.tenant_id for row in rows] == ["acme-a", "acme-b"]
            assert [row.is_default for row in rows] == [False, True]
            assert derive_standing("u-1", tuple(rows)).memberships == 2
            assert await memberships.revoke("acme-a", "u-1") is True
            assert await memberships.revoke("acme-a", "u-1") is False
            assert await memberships.revoke("acme-b", "u-1") is True
            remaining = await memberships.list_for_user("u-1")
            assert derive_standing("u-1", tuple(remaining)).memberships == 0
            scoped = await memberships.list_for_tenant("acme-b")
            assert all(row.tenant_id == "acme-b" for row in scoped)
        finally:
            await pool.dispose()

    asyncio.run(scenario())
