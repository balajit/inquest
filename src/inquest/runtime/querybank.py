"""Saved diagnostic query bank. Templates only — values never persist.

A saved query is a parameterized template plus the catalog hash it was planned
against. Reuse compares hashes: match executes, mismatch revalidates, and only
fully resolving templates run. The counter and last-executed stamp ride every
attempt; verbatim SQL is never bankable because it carries literal values.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.model import TableRef
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.runtime.db import DatabaseDialect
from inquest.runtime.diagnostics import PlanReason

logger = get_logger(__name__)

BANK_HARD_CAP = 10_000
"""Maximum saved templates per tenant. Hits fail loud; nothing is evicted silently."""


class SavedQuery(BaseModel):
    """One banked template. No literal values anywhere in this envelope."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(pattern=r"^[0-9a-f]{64}$", description="sha256 of template+tables+dialect.")
    tenant_id: str = Field(min_length=1, description="Owning tenant.")
    template: str = Field(min_length=1, description="Parameterized text, ? placeholders only.")
    tables: tuple[TableRef, ...] = Field(description="Allowlisted tables it touches.")
    dialect: DatabaseDialect = Field(description="Dialect the template was rendered for.")
    reason: PlanReason = Field(description="Which planner template produced it.")
    created: datetime = Field(description="First generation, UTC.")
    execution_count: int = Field(default=0, ge=0, description="Attempts executed.")
    catalog_hash: str = Field(min_length=1, description="Catalog fingerprint planned against.")
    last_executed_at: datetime | None = Field(default=None, description="Most recent attempt, UTC.")


class QueryBankFullError(ValueError):
    """Tenant hit the bank hard cap. Refused loudly; nothing evicted silently."""

    def __init__(self, tenant_id: str, cap: int = BANK_HARD_CAP) -> None:
        super().__init__(f"query bank full for tenant: {tenant_id} (cap {cap})")
        self.tenant_id = tenant_id
        self.cap = cap


@runtime_checkable
class QueryBankPort(Protocol):
    """Template bank. Sync signatures; async sessions ride the bridge."""

    def save(self, entry: SavedQuery) -> SavedQuery:
        """Upsert one template. Existing ids return stored (counters preserved)."""
        ...

    def record_execution(
        self, tenant_id: str, query_id: str, at: datetime, catalog_hash: str
    ) -> SavedQuery | None:
        """Atomic increment plus stamp. None when the template is absent."""
        ...

    def get(self, tenant_id: str, query_id: str) -> SavedQuery | None:
        """Return one template, or None when absent."""
        ...

    def list(self, tenant_id: str, limit: int = 100) -> list[SavedQuery]:
        """Hottest templates first: execution count desc, created asc."""
        ...


def template_tables(query_tables: tuple[str, ...], datasource_id: str) -> tuple[TableRef, ...]:
    """Project planned table names onto refs for the bank envelope."""
    return tuple(TableRef(datasource_id=datasource_id, table_name=name) for name in query_tables)


@traced("runtime.querybank.revalidate")
@timed("runtime.querybank.revalidate")
def revalidate(
    entry: SavedQuery,
    catalog_hash: str,
    resolve: Callable[[str], object | None] | None = None,
) -> bool:
    """Whether a banked template may run against this catalog revision.

    Same hash runs as-is. A new hash requires every referenced table to still
    resolve through the caller's resolver; the caller rewrites catalog_hash
    on success and refuses naming the missing tables otherwise. Without a
    resolver a changed hash never admits: the caller cannot prove liveness.
    Verbatim shapes never reach here — only planner-built templates.
    """
    if entry.catalog_hash == catalog_hash:
        return True
    if resolve is None:
        return False
    return all(resolve(ref.table_name) is not None for ref in entry.tables)


__all__ = [
    "BANK_HARD_CAP",
    "QueryBankFullError",
    "QueryBankPort",
    "SavedQuery",
    "revalidate",
    "template_tables",
]
