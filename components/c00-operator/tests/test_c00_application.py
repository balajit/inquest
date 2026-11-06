"""C00 application tests: validation findings, union helper, stored round-trip."""

from __future__ import annotations

import asyncio

from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.persistence.core.base import MetadataBase
from inquest.operator.applications import (
    ApplicationProfile,
    union_services,
    validate_application,
)
from inquest.operator.model import Tenant
from inquest.operator.persistence.stores import DbApplicationStore, DbTenantStore


class _Repos:
    """Scripted resolver. Known roots answer services; unknown answers None."""

    def __init__(self, rows: dict[str, tuple[str, ...]]) -> None:
        self._rows = rows

    async def repo_services(self, repo_root: str) -> tuple[str, ...] | None:
        return self._rows.get(repo_root)


def _profile(**overrides: object) -> ApplicationProfile:
    fields: dict[str, object] = {
        "tenant_id": "acme-shop",
        "name": "checkout",
        "repos": ("shop/checkout",),
        "services": ("checkout-handler",),
        "owner_team": "checkout",
        "contact": "checkout-team",
    }
    fields.update(overrides)
    return ApplicationProfile(**fields)  # type: ignore[arg-type]


def test_validate_accepts_covered_union() -> None:
    """Asserted services inside the repo union pass clean."""

    async def scenario() -> None:
        findings = await validate_application(
            _profile(), _Repos({"shop/checkout": ("checkout-handler",)})
        )
        assert findings == ()

    asyncio.run(scenario())


def test_validate_fails_invention() -> None:
    """Unknown repos and unserved services are errors, never warnings."""
    repos = _Repos({"shop/checkout": ("checkout-handler",)})

    async def scenario() -> list[str]:
        unknown = await validate_application(_profile(repos=("shop/ghost",)), repos)
        invented = await validate_application(_profile(services=("ghost-service",)), repos)
        return [finding.code for finding in (*unknown, *invented)]

    assert asyncio.run(scenario()) == [
        "unknown-repo",
        "invented-service",
        "invented-service",
    ]


def test_validate_warns_on_missing_owner() -> None:
    """Missing owner details warn: reviewable, never blocking at this layer."""

    async def scenario() -> None:
        findings = await validate_application(
            _profile(owner_team="", contact=""),
            _Repos({"shop/checkout": ("checkout-handler",)}),
        )
        assert [finding.code for finding in findings] == ["no-owner"]
        assert all(finding.severity == "warning" for finding in findings)

    asyncio.run(scenario())


def test_union_services_sorts_and_dedups() -> None:
    """Union helper is deterministic for review display."""
    assert union_services((("a", ("x", "y")), ("b", ("y", "z")))) == ("x", "y", "z")


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


def test_application_round_trips() -> None:
    """Applications persist per tenant; natural keys upsert."""

    async def scenario() -> None:
        pool = _pool()
        try:
            async with pool.engine(DatabaseName.METADATA).begin() as conn:
                await conn.run_sync(MetadataBase.metadata.create_all)
            await DbTenantStore(pool).create(Tenant(tenant_id="acme-shop"))
            store = DbApplicationStore(pool)
            await store.put(_profile())
            fetched = await store.get("acme-shop", "checkout")
            assert fetched is not None and fetched.services == ("checkout-handler",)
            assert fetched.systems == ()
            assert (await store.get("acme-shop", "missing")) is None
            assert [row.name for row in await store.list_for_tenant("acme-shop")] == ["checkout"]
            await store.put(_profile(services=("checkout-handler", "checkout-api")))
            assert (await store.get("acme-shop", "checkout")).services == (  # type: ignore[union-attr]
                "checkout-handler",
                "checkout-api",
            )
        finally:
            await pool.dispose()

    asyncio.run(scenario())
