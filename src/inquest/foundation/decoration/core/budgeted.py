"""Budget accounting. Records cost per call; ledger failures never fail the call."""

from __future__ import annotations

import functools
import time
from collections.abc import Awaitable, Callable
from typing import ParamSpec, TypeVar

from inquest.foundation.decoration.interface import BudgetEntry, LedgerPort

P = ParamSpec("P")
T = TypeVar("T")


def _cost_of(result: object) -> tuple[int, int]:
    tokens = getattr(result, "tokens", 0)
    rows = getattr(result, "rows", 0)
    try:
        return int(tokens), int(rows)
    except (TypeError, ValueError):
        return 0, 0


async def _record(ledger: LedgerPort, entry: BudgetEntry) -> None:
    try:
        await ledger.record(entry)
    except Exception:
        return


def budgeted(
    ledger: LedgerPort, operation: str | None = None
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Awaitable[T]]]:
    """Account one async call into the ledger. Fail-open on ledger errors."""

    def _decorator(func: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        name = operation or func.__qualname__

        @functools.wraps(func)
        async def _wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            started = time.monotonic()
            try:
                result: T = await func(*args, **kwargs)
            except Exception:
                await _record(
                    ledger,
                    BudgetEntry(operation=name, elapsed_s=time.monotonic() - started, ok=False),
                )
                raise
            tokens, rows = _cost_of(result)
            await _record(
                ledger,
                BudgetEntry(
                    operation=name,
                    elapsed_s=time.monotonic() - started,
                    ok=True,
                    tokens=tokens,
                    rows=rows,
                ),
            )
            return result

        return _wrapper

    return _decorator
