"""In-memory ledger fake for budgeted contract tests. Test-only."""

from __future__ import annotations

from inquest.foundation.decoration.interface import BudgetEntry


class InMemoryLedger:
    """Append-only entries. Never raises on record."""

    def __init__(self) -> None:
        self.entries: list[BudgetEntry] = []

    async def record(self, entry: BudgetEntry) -> None:
        """Append one entry."""
        self.entries.append(entry)


class FailingLedger:
    """Always raises. Proves budgeted stays fail-open."""

    async def record(self, entry: BudgetEntry) -> None:
        """Raise instead of recording."""
        raise RuntimeError(f"ledger down: {entry.operation}")
