"""Query bank port fakes for consumer tests. Deterministic, no I/O."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from inquest.runtime.querybank import (
    BANK_HARD_CAP,
    DependencyEnvelope,
    QueryBankFullError,
    QueryBankPort,
    SavedQuery,
    TableDependency,
)


class ScriptedQueryBank:
    """QueryBankPort fake over a map. Storage delegates to recorded entries."""

    def __init__(self, *entries: SavedQuery) -> None:
        self._entries: dict[tuple[str, str], SavedQuery] = {}
        for entry in entries:
            self._entries[(entry.tenant_id, entry.id)] = entry

    def save(self, entry: SavedQuery) -> SavedQuery:
        """Upsert one template. Existing ids return stored."""
        key = (entry.tenant_id, entry.id)
        if key in self._entries:
            return self._entries[key]
        owned = [key for key in self._entries if key[0] == entry.tenant_id]
        if len(owned) >= BANK_HARD_CAP:
            raise QueryBankFullError(entry.tenant_id)
        self._entries[key] = entry
        return entry

    def record_execution(self, tenant_id: str, query_id: str, at: datetime) -> SavedQuery | None:
        """Atomic-feeling increment plus stamp. None when absent."""
        stored = self._entries.get((tenant_id, query_id))
        if stored is None:
            return None
        updated = stored.model_copy(
            update={
                "execution_count": stored.execution_count + 1,
                "last_executed_at": at,
            }
        )
        self._entries[(tenant_id, query_id)] = updated
        return updated

    def get(self, tenant_id: str, query_id: str) -> SavedQuery | None:
        """Return one template, or None when absent."""
        return self._entries.get((tenant_id, query_id))

    def list(self, tenant_id: str, limit: int = 100) -> list[SavedQuery]:
        """Hottest first: execution count desc, created asc."""
        owned = [entry for key, entry in self._entries.items() if key[0] == tenant_id]
        owned.sort(key=lambda entry: (-entry.execution_count, entry.created))
        return owned[: max(1, limit)]


def assert_query_bank_port_contract(make: Callable[[], QueryBankPort]) -> None:
    """Shared QueryBankPort shape: upsert keeps counters, records count."""
    from datetime import UTC

    from inquest.code_intel.model import TableRef
    from inquest.runtime.db import DatabaseDialect
    from inquest.runtime.diagnostics import PlanReason

    port = make()
    assert isinstance(port, QueryBankPort)
    entry = SavedQuery(
        id="0" * 64,
        tenant_id="t",
        template="SELECT a FROM t WHERE a = ?",
        dialect=DatabaseDialect.POSTGRESQL,
        reason=PlanReason.PK_LOOKUP,
        created=datetime(2026, 1, 1, tzinfo=UTC),
        dependencies=DependencyEnvelope(
            tables=(TableDependency(table=TableRef(datasource_id="shop", table_name="orders")),),
            reason=PlanReason.PK_LOOKUP,
            dialect=DatabaseDialect.POSTGRESQL,
        ),
    )
    assert port.get("t", "0" * 64) is None
    stored = port.save(entry)
    assert stored.execution_count == 0
    assert port.save(entry).execution_count == 0
    recorded = port.record_execution("t", "0" * 64, datetime(2026, 1, 2, tzinfo=UTC))
    assert recorded is not None and recorded.execution_count == 1
    assert port.record_execution("t", "missing", datetime(2026, 1, 2, tzinfo=UTC)) is None
    assert [e.id for e in port.list("t")] == ["0" * 64]
    assert port.list("other") == []


__all__ = ["ScriptedQueryBank", "assert_query_bank_port_contract"]
