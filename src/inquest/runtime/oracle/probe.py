"""Oracle connectivity probe. Oracle specifics; the generic seam lives in db."""

from __future__ import annotations

from sqlalchemy import text

from inquest.foundation.resiliency import FailureKind, ResiliencyError
from inquest.runtime.oracle.engine import create_oracle_engine


def select_one_sync(dsn: str) -> None:
    """Run SELECT 1 FROM DUAL over a sync engine. Blocking; runs on the bridge.

    Takes a plain DSN string and knows only Oracle: callers reach it through
    the dialect-blind ``run_select_one`` seam in ``inquest.runtime.db``.
    Raises on any failure.
    """
    engine = create_oracle_engine(dsn)
    try:
        with engine.connect() as conn:
            value = conn.scalar(text("SELECT 1 FROM DUAL"))
            if value != 1:
                raise ResiliencyError(FailureKind.UNAVAILABLE, "unexpected probe row")
    finally:
        engine.dispose()


__all__ = ["select_one_sync"]
