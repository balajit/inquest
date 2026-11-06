"""C00 record tests: lifecycle edges, revision minting, stored transitions."""

from __future__ import annotations

import asyncio

import pytest

from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.persistence.core.base import MetadataBase
from inquest.operator.onboarding import (
    OperatorRecord,
    RecordTransitionError,
    canonical_shape,
    mint_revision,
    transition_record,
)
from inquest.operator.persistence.stores import DbOperatorRecordStore


def _record(**overrides: object) -> OperatorRecord:
    fields: dict[str, object] = {
        "tenant_id": "acme-shop",
        "kind": "profile",
        "requester": "u-1",
        "reason": "onboard checkout",
    }
    fields.update(overrides)
    return OperatorRecord(**fields)  # type: ignore[arg-type]


def test_legal_edges_move_forward() -> None:
    """Each documented edge moves forward and keeps the payload."""
    record = _record()
    for nxt in ("validating", "proving", "in_review", "active"):
        record = transition_record(record, nxt)
        assert record.state == nxt
    assert record.tenant_id == "acme-shop" and record.kind == "profile"
    assert transition_record(_record(), "archived").state == "archived"
    assert transition_record(_record(state="in_review"), "returned").state == "returned"
    assert transition_record(_record(state="returned"), "validating").state == "validating"


def test_illegal_edges_fail_closed() -> None:
    """Backward moves, self loops, and exits from terminal states raise."""
    with pytest.raises(RecordTransitionError):
        transition_record(_record(), "requested")
    with pytest.raises(RecordTransitionError):
        transition_record(_record(), "active")
    with pytest.raises(RecordTransitionError):
        transition_record(_record(state="active"), "in_review")
    with pytest.raises(RecordTransitionError):
        transition_record(_record(state="archived"), "validating")
    with pytest.raises(RecordTransitionError):
        transition_record(_record(state="requested"), "bogus")


def test_revision_mint_is_deterministic() -> None:
    """Same canonical shape always mints the same 16-hex digest."""
    first = mint_revision(canonical_shape({"b": [1, 2], "a": "x"}))
    assert first == mint_revision(canonical_shape({"a": "x", "b": [1, 2]}))
    assert len(first) == 16
    assert mint_revision(canonical_shape({"a": "y"})) != first


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


def test_record_round_trip_and_guarded_transition() -> None:
    """Records persist; illegal stored transitions fail without writing."""

    async def scenario() -> None:
        pool = _pool()
        try:
            async with pool.engine(DatabaseName.METADATA).begin() as conn:
                await conn.run_sync(MetadataBase.metadata.create_all)
            store = DbOperatorRecordStore(pool)
            record_id, opened = await store.open(_record())
            assert opened.state == "requested"
            assert (await store.get(record_id)) == opened
            assert (await store.get("not-a-uuid")) is None
            moved = await store.transition(record_id, "validating")
            assert moved is not None and moved.state == "validating"
            with pytest.raises(RecordTransitionError):
                await store.transition(record_id, "active")
            assert (await store.get(record_id)) is not None
            assert (await store.get(record_id)).state == "validating"  # type: ignore[union-attr]
            listed = await store.list_for_tenant("acme-shop")
            assert [row_id for row_id, _ in listed] == [record_id]
            assert await store.list_for_tenant("acme-other") == []
            assert await store.transition("not-a-uuid", "validating") is None
        finally:
            await pool.dispose()

    asyncio.run(scenario())
