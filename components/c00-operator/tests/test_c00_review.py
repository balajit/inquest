"""C00 review tests: decisions, change log, stuck-record sweep."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.persistence.core.base import MetadataBase
from inquest.operator.changes import record_change
from inquest.operator.model import ProfileChange
from inquest.operator.onboarding import OperatorRecord, RecordTransitionError, review_record
from inquest.operator.persistence.stores import DbChangeStore, DbOperatorRecordStore


def _record(state: str = "in_review") -> OperatorRecord:
    return OperatorRecord(
        tenant_id="acme-shop",
        kind="profile",
        state=state,
        requester="u-1",
        reason="onboard checkout",
    )


def test_review_approves_rejects_returns() -> None:
    """Decisions move the record; approve requires the minted revision."""
    approved = _record()
    done = review_record(approved, "root", "approve", approved_revision="rev-9f")
    assert done.state == "active" and done.approved_revision == "rev-9f"
    assert done.reviewer == "root"
    refused = _record()
    with pytest.raises(ValueError):
        review_record(refused, "root", "approve")
    assert review_record(_record(), "root", "reject").state == "archived"
    assert review_record(_record(), "root", "return").state == "returned"
    with pytest.raises((ValueError, RecordTransitionError)):
        review_record(_record(), "root", "maybe")
    with pytest.raises(RecordTransitionError):
        review_record(_record(state="requested"), "root", "approve", "rev-1")


def test_change_record_carries_no_content() -> None:
    """Change rows hold digests and refs, never payloads."""
    change = record_change("acme-shop", "checkout", "subjects", "aaa", "bbb", "rec-1", "u-1")
    assert isinstance(change, ProfileChange)
    assert change.old_digest == "aaa" and change.actor == "u-1"


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


def test_review_flow_persists_and_sweeps() -> None:
    """Approve/reject land in the row; stuck query finds only open old rows."""

    async def scenario() -> None:
        pool = _pool()
        try:
            async with pool.engine(DatabaseName.METADATA).begin() as conn:
                await conn.run_sync(MetadataBase.metadata.create_all)
            records = DbOperatorRecordStore(pool)
            changes = DbChangeStore(pool)
            record_id, _ = await records.open(_record(state="requested"))
            await records.transition(record_id, "validating")
            await records.transition(record_id, "proving")
            await records.transition(record_id, "in_review")
            decided = await changes.review(record_id, "root", "approve", "rev-9f")
            assert decided is not None and decided.state == "active"
            assert decided.reviewer == "root"
            await changes.append(
                record_change("acme-shop", "checkout", "subjects", "a", "b", record_id, "root")
            )
            await changes.append(
                record_change("acme-shop", "checkout", "vocabulary", "b", "c", record_id, "root")
            )
            history = await changes.list_for_profile("acme-shop", "checkout")
            assert [row.field for row in history] == ["subjects", "vocabulary"]
            assert await changes.list_for_profile("acme-shop", "missing") == []
            stuck_id, _ = await records.open(_record(state="requested"))
            assert stuck_id != record_id
            future = await changes.stuck_records(
                "acme-shop", datetime.now(UTC) + timedelta(hours=1)
            )
            assert [row_id for row_id, _ in future] == [stuck_id]
            past = await changes.stuck_records("acme-shop", datetime.now(UTC) - timedelta(hours=1))
            assert past == []
            assert await changes.stuck_records("acme-other", datetime.now(UTC)) == []
        finally:
            await pool.dispose()

    asyncio.run(scenario())
