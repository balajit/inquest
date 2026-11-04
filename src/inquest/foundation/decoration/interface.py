"""Seam. Ledgers implement this; budgeted consumes it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class BudgetEntry:
    """One accounted call. Tokens and rows come from the result when present."""

    operation: str
    elapsed_s: float
    ok: bool
    tokens: int = 0
    rows: int = 0


@runtime_checkable
class LedgerPort(Protocol):
    """Sink for budget entries. In-memory now, durable later."""

    async def record(self, entry: BudgetEntry) -> None:
        """Persist one entry. Never raises for the caller (see budgeted)."""
        ...
