"""DbRepoInventory tests: DB-backed port, mined-state preservation, bootstrap-archive."""

from __future__ import annotations

import asyncio
import json

import pytest

from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.registry.model import ServiceConnection
from inquest.registry.persistence.stores import DbRepositoryRegistryStore
from inquest.routing.inventory import DbRepoInventory, bootstrap_inventory_from_file
from inquest.routing.model import RepoEntry, RepoInventoryError


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


async def _setup(pool: EnginePool) -> None:
    async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
        await conn.run_sync(InvestigationsBase.metadata.create_all)


def _entry(**overrides: object) -> RepoEntry:
    fields: dict[str, object] = {
        "repo_root": "shop/checkout",
        "service_names": ("checkout-handler",),
        "datasource_ids": ("checkout",),
        "owns": ("orders",),
        "summary": "Takes payment for orders.",
    }
    fields.update(overrides)
    return RepoEntry(**fields)  # type: ignore[arg-type]


def test_round_trip_and_tenant_isolation() -> None:
    """Writes land in the database; tenants never see each other's rows."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            inventory = DbRepoInventory(DbRepositoryRegistryStore(pool))
            assert await inventory.list_repos("t") == ()
            await inventory.add_or_update("t", _entry())
            (row,) = await inventory.list_repos("t")
            assert row.summary == "Takes payment for orders."
            assert await inventory.list_repos("other") == ()
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_inventory_write_preserves_mined_state() -> None:
    """Curated edits merge; connections, revision, and evidence survive."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            store = DbRepositoryRegistryStore(pool)
            from inquest.registry.assembly import onboard_repository
            from inquest.registry.services import stamp_details

            edge = ServiceConnection(
                from_repo_root="shop/checkout",
                to_logical="pricing",
                via="rest-client",
                status="UNRESOLVED",
                reason="logical-only",
            )
            await store.record(
                stamp_details(
                    onboard_repository(
                        "t",
                        "shop/checkout",
                        "checkout",
                        ("checkout-handler",),
                        ("checkout",),
                        "Takes payment for orders.",
                        (edge,),
                        owns=("orders",),
                        source_revision="abc123",
                        evidence={"captured_by": "scan-a"},
                    )
                )
            )
            inventory = DbRepoInventory(store)
            await inventory.add_or_update("t", _entry(summary="Takes payment fast."))
            (row,) = await inventory.list_repos("t")
            assert row.summary == "Takes payment fast."
            stored = await store.get("t", "shop/checkout")
            assert stored is not None
            assert [item.to_logical for item in stored.external_services] == ["pricing"]
            assert stored.source_revision == "abc123"
            assert stored.evidence == {"captured_by": "scan-a"}
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_remove_needs_existing_row() -> None:
    """Unknown roots fail closed; removals delete exactly one capture."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            inventory = DbRepoInventory(DbRepositoryRegistryStore(pool))
            with pytest.raises(RepoInventoryError):
                await inventory.remove("t", "shop/missing")
            await inventory.add_or_update("t", _entry())
            await inventory.remove("t", "shop/checkout")
            assert await inventory.list_repos("t") == ()
            with pytest.raises(RepoInventoryError):
                await inventory.remove("t", "shop/checkout")
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_bootstrap_loads_then_archives(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Every snapshot row lands in the DB before the file moves to archive."""
    snapshot = tmp_path / "inventory.json"
    snapshot.write_text(
        json.dumps(
            {
                "revision": "bench-1",
                "repos": [
                    _entry().model_dump(mode="json"),
                    _entry(
                        repo_root="shop/cart",
                        service_names=("cart-handler",),
                        datasource_ids=("cart",),
                        owns=("cart",),
                        summary="Holds items before purchase.",
                    ).model_dump(mode="json"),
                ],
            }
        ),
        encoding="utf-8",
    )
    archive = tmp_path / "archive"

    async def scenario() -> tuple[int, object, tuple]:
        pool = _pool()
        try:
            await _setup(pool)
            store = DbRepositoryRegistryStore(pool)
            count, archived = await bootstrap_inventory_from_file(
                snapshot, archive_dir=archive, store=store, tenant_id="t"
            )
            rows = await DbRepoInventory(store).list_repos("t")
            return count, archived, rows
        finally:
            await pool.dispose()

    count, archived, rows = asyncio.run(scenario())
    assert count == 2
    assert not snapshot.exists()
    assert archived.parent == archive
    assert archived.exists()
    assert json.loads(archived.read_text(encoding="utf-8"))["revision"] == "bench-1"
    assert [row.repo_root for row in rows] == ["shop/cart", "shop/checkout"]


def test_bootstrap_refuses_corrupt_snapshot(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Corrupt files fail closed: nothing stored, file untouched, archive empty."""
    snapshot = tmp_path / "inventory.json"
    snapshot.write_text("{not json", encoding="utf-8")
    archive = tmp_path / "archive"

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            with pytest.raises(RepoInventoryError):
                await bootstrap_inventory_from_file(
                    snapshot,
                    archive_dir=archive,
                    store=DbRepositoryRegistryStore(pool),
                    tenant_id="t",
                )
        finally:
            await pool.dispose()

    asyncio.run(scenario())
    assert snapshot.exists()
    assert not archive.exists() or list(archive.iterdir()) == []
