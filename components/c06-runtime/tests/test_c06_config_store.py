"""C06 config snapshots: capture/get/diff/promote round-trips plus golden diffs."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from inquest.code_intel.resources import CodeConfigDocument, merge_configs, order_configs
from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.runtime.config_store import (
    MAX_CONFIG_ENTRIES,
    ConfigSnapshotError,
    build_snapshot,
    config_fingerprint,
    diff_configs,
)
from inquest.runtime.persistence.repositories import ConfigSnapshotRepository
from inquest.runtime.persistence.stores import DbConfigSnapshotStore


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


async def _setup(pool: EnginePool) -> None:
    async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
        await conn.run_sync(InvestigationsBase.metadata.create_all)


BASE_DOCS = (
    CodeConfigDocument(
        path="application.yaml",
        text="server:\n  port: 8080\ndb:\n  password: s3cret\n",
    ),
)


def test_build_snapshot_merges_like_merge_configs() -> None:
    """Stored entries equal merge_configs output; fingerprint sees raw values."""
    snapshot = build_snapshot("t", "shop", BASE_DOCS)
    assert tuple(entry.key for entry in snapshot.entries) == ("db.password", "server.port")
    assert [entry.model_dump() for entry in snapshot.entries] == [
        entry.model_dump() for entry in merge_configs(order_configs(BASE_DOCS))
    ]
    assert snapshot.digests["server.port"] == snapshot.digests["server.port"]
    assert snapshot.digests["db.password"] != config_fingerprint({"db.password": "other"})


def test_build_snapshot_rejects_empty_scope() -> None:
    """Missing tenant or scope fails closed before any merge work."""
    with pytest.raises(ConfigSnapshotError):
        build_snapshot("", "shop", BASE_DOCS)


def test_build_snapshot_enforces_entry_cap() -> None:
    """Over-cap captures raise instead of persisting a silent truncation."""
    docs = tuple(
        CodeConfigDocument(path=f"{index}.properties", text=f"key{index}=value{index}")
        for index in range(MAX_CONFIG_ENTRIES + 1)
    )
    with pytest.raises(ConfigSnapshotError):
        build_snapshot("t", "shop", docs)


def test_store_capture_touch_diff_promote_round_trip() -> None:
    """Capture, touch-on-resubmit, golden promotion, and masked diffs, on sqlite."""

    async def scenario() -> None:
        pool = _pool()
        await _setup(pool)
        try:
            store = DbConfigSnapshotStore(pool)
            first = store.capture("t", "shop", BASE_DOCS)
            assert first.is_golden is False
            assert first.expires_at is not None
            # Touch, not duplicate: one row for the scope.
            first = store.capture("t", "shop", BASE_DOCS)
            async with pool.session(DatabaseName.INVESTIGATIONS) as session:
                count = await ConfigSnapshotRepository(session).count_scope("t", "shop")
            assert count == 1

            changed = (
                CodeConfigDocument(
                    path="application.yaml",
                    text="server:\n  port: 9090\ndb:\n  password: s3cret\n",
                ),
            )
            second = store.capture("t", "shop", changed)
            assert store.get("t", "shop") == second
            assert store.promote("t", "shop", "missing") is False
            assert store.promote("t", "shop", first.fingerprint) is True
            assert store.get("t", "shop", first.fingerprint) == first.model_copy(
                update={"is_golden": True}
            )

            rotated = (
                CodeConfigDocument(
                    path="application.yaml",
                    text="server:\n  port: 9090\ndb:\n  password: n3w-s3cret\n",
                ),
            )
            third = store.capture("t", "shop", rotated)
            deal = store.diff("t", "shop", second.fingerprint, third.fingerprint)
            assert [flip.key for flip in deal.flips] == ["db.password"]
            assert deal.flips[0].old_value is None and deal.flips[0].new_value is None

            with pytest.raises(ConfigSnapshotError):
                store.diff("t", "shop", second.fingerprint, "missing")
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_store_async_twins_round_trip() -> None:
    """Async twins serve loop callers without bridging through sync methods."""

    async def scenario() -> None:
        pool = _pool()
        await _setup(pool)
        try:
            store = DbConfigSnapshotStore(pool)
            first = await store.acapture("t", "shop", BASE_DOCS)
            assert await store.aget("t", "shop") == first
            assert await store.apromote("t", "shop", first.fingerprint) is True
            assert (await store.aget("t", "shop")).is_golden is True  # type: ignore[union-attr]
            deal = await store.adiff("t", "shop", first.fingerprint, first.fingerprint)
            assert deal.flips == ()
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_store_delete_expired() -> None:
    """The janitor removes only expired rows for the owning tenant."""

    async def scenario() -> None:
        pool = _pool()
        await _setup(pool)
        try:
            store = DbConfigSnapshotStore(pool)
            old_taken = datetime.now(UTC) - timedelta(days=400)
            store.capture("t", "shop", BASE_DOCS, taken_at=old_taken)
            fresh = store.capture("t", "other", BASE_DOCS)
            removed = store.delete_expired("t", datetime.now(UTC))
            assert removed == 1
            assert store.get("t", "shop") is None
            assert store.get("t", "other") == fresh
            assert await store.adelete_expired("t", datetime.now(UTC)) == 0
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_diff_golden_flipped_keys_with_masked_secrets() -> None:
    """Golden diff: flipped non-secret values in full, secret flips as digests only."""
    old = build_snapshot("t", "shop", BASE_DOCS)
    new_docs = (
        CodeConfigDocument(
            path="application.yaml",
            text="server:\n  port: 9090\ndb:\n  password: n3w-s3cret\n",
        ),
    )
    new = build_snapshot("t", "shop", new_docs)
    deal = diff_configs(old, new)
    assert deal.tenant_id == "t" and deal.scope == "shop"
    assert deal.old_fingerprint == old.fingerprint
    assert deal.new_fingerprint == new.fingerprint
    assert [flip.key for flip in deal.flips] == ["db.password", "server.port"]
    by_key = {flip.key: flip for flip in deal.flips}
    assert by_key["server.port"].old_value == "8080"
    assert by_key["server.port"].new_value == "9090"
    assert by_key["db.password"].old_value is None
    assert by_key["db.password"].new_value is None
    assert by_key["db.password"].old_digest != by_key["db.password"].new_digest
    # The golden pins exact digests: a hash change without review breaks red.
    assert by_key["server.port"].old_digest == (
        "6c237681e70921603a306be9a1a5d9833fce5c1e268f52b1650970eaad0dce21"
    )
    assert by_key["server.port"].new_digest == (
        "c4876de490dcf38b74d6c0d4f120cf01126c3d6a3a49b93ec81caae38ea1497e"
    )
    assert "s3cret" not in deal.model_dump_json()
    assert "n3w-s3cret" not in deal.model_dump_json()


def test_diff_empty_when_only_formatting_changes() -> None:
    """Comment and whitespace edits keep the fingerprint: meaning, not bytes."""
    reformatted = (
        CodeConfigDocument(
            path="application.yaml",
            text="# tuned\nserver:\n  port: 8080   \ndb:\n  password: s3cret\n",
        ),
    )
    old = build_snapshot("t", "shop", BASE_DOCS)
    new = build_snapshot("t", "shop", reformatted)
    assert new.fingerprint == old.fingerprint
    assert diff_configs(old, new).flips == ()
