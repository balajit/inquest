"""Saved diagnostic query bank. Templates and direct dependencies only."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.model import TableRef, TableSchema
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.runtime.db import DatabaseDialect
from inquest.runtime.diagnostics import PlanReason

logger = get_logger(__name__)

BANK_HARD_CAP = 10_000
"""Maximum saved templates per tenant. Hits fail loud; nothing is evicted silently."""


class QueryBankFullError(ValueError):
    """Tenant hit the bank hard cap. Refused loudly; nothing evicted silently."""

    def __init__(self, tenant_id: str, cap: int = BANK_HARD_CAP) -> None:
        super().__init__(f"query bank full for tenant: {tenant_id} (cap {cap})")
        self.tenant_id = tenant_id
        self.cap = cap


class TableDependency(BaseModel):
    """One qualified table and the columns required by a saved plan."""

    model_config = ConfigDict(frozen=True)

    table: TableRef
    columns: tuple[str, ...] = Field(default=())


class JoinDependency(BaseModel):
    """One qualified join edge required by a saved plan."""

    model_config = ConfigDict(frozen=True)

    left_table: TableRef
    left_column: str = Field(min_length=1)
    right_table: TableRef
    right_column: str = Field(min_length=1)


class DependencyEnvelope(BaseModel):
    """Frozen, typed dependency set for direct catalog and grant validation."""

    model_config = ConfigDict(frozen=True)

    tables: tuple[TableDependency, ...] = Field(min_length=1)
    joins: tuple[JoinDependency, ...] = ()
    reason: PlanReason
    dialect: DatabaseDialect


class SavedQuery(BaseModel):
    """One banked template. No literal values anywhere in this envelope."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(pattern=r"^[0-9a-f]{64}$", description="sha256 of template+tables+dialect.")
    tenant_id: str = Field(min_length=1, description="Owning tenant.")
    template: str = Field(min_length=1, description="Parameterized text, ? placeholders only.")
    dependencies: DependencyEnvelope = Field(description="Exact catalog dependencies.")
    dialect: DatabaseDialect = Field(description="Dialect the template was rendered for.")
    reason: PlanReason = Field(description="Which planner template produced it.")
    created: datetime = Field(description="First generation, UTC.")
    execution_count: int = Field(default=0, ge=0, description="Attempts executed.")
    last_executed_at: datetime | None = Field(default=None, description="Most recent attempt, UTC.")


@runtime_checkable
class QueryBankPort(Protocol):
    """Template bank. Sync signatures; async sessions ride the bridge."""

    def save(self, entry: SavedQuery) -> SavedQuery:
        """Upsert one template. Existing ids return stored (counters preserved)."""
        ...

    def record_execution(self, tenant_id: str, query_id: str, at: datetime) -> SavedQuery | None:
        """Atomic increment plus stamp. None when the template is absent."""
        ...

    def get(self, tenant_id: str, query_id: str) -> SavedQuery | None:
        """Return one template, or None when absent."""
        ...

    def list(self, tenant_id: str, limit: int = 100) -> list[SavedQuery]:
        """Hottest templates first: execution count desc, created asc."""
        ...


def template_dependencies(
    query_tables: tuple[str, ...],
    required_columns: dict[str, tuple[str, ...]],
    joins: tuple[JoinDependency, ...],
    reason: PlanReason,
    dialect: DatabaseDialect,
    catalog: Sequence[TableSchema],
    datasource_id: str,
) -> DependencyEnvelope:
    """Project a plan onto qualified tables and the columns it requires."""
    dependencies: list[TableDependency] = []
    for name in query_tables:
        schema = next(
            (
                table
                for table in catalog
                if table.table_ref.datasource_id == datasource_id
                and table.table_ref.table_name == name
            ),
            None,
        )
        if schema is None:
            raise ValueError(f"missing planned dependency: {name}")
        dependencies.append(
            TableDependency(
                table=schema.table_ref,
                columns=required_columns.get(name, ()),
            )
        )
    return DependencyEnvelope(
        tables=tuple(dependencies), joins=joins, reason=reason, dialect=dialect
    )


@traced("runtime.querybank.revalidate")
@timed("runtime.querybank.revalidate")
def revalidate(
    entry: SavedQuery,
    catalog: Sequence[TableSchema],
    grant_check: Callable[[TableRef], bool] | None = None,
) -> bool:
    """Validate every saved table, required column, and current grant directly."""
    by_ref = {
        (
            table.table_ref.datasource_id,
            table.table_ref.schema_name,
            table.table_ref.table_name,
        ): table
        for table in catalog
    }
    for dependency in entry.dependencies.tables:
        current = by_ref.get(
            (
                dependency.table.datasource_id,
                dependency.table.schema_name,
                dependency.table.table_name,
            )
        )
        if current is None or any(
            column not in {item.name for item in current.columns} for column in dependency.columns
        ):
            return False
        if grant_check is not None and not grant_check(dependency.table):
            return False
    return True


__all__ = [
    "BANK_HARD_CAP",
    "DependencyEnvelope",
    "QueryBankFullError",
    "QueryBankPort",
    "SavedQuery",
    "JoinDependency",
    "TableDependency",
    "revalidate",
    "template_dependencies",
]
