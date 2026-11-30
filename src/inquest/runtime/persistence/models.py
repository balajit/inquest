"""C06 investigations tables. Catalog snapshots plus the diagnostic query bank."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from inquest.foundation.persistence.core.base import InvestigationsBase


class DatasourceCatalogRow(InvestigationsBase):
    """Stored datasource catalog. One current row per (tenant_id, datasource_id)."""

    __tablename__ = "datasource_catalog_snapshot"
    __table_args__ = (
        UniqueConstraint("tenant_id", "datasource_id", name="uq_catalog_tenant_source"),
        Index("ix_catalog_tenant_source", "tenant_id", "datasource_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    datasource_id: Mapped[str] = mapped_column(String(128), nullable=False)
    dialect: Mapped[str] = mapped_column(String(16), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False, default=list)
    counts: Mapped[dict[str, int] | None] = mapped_column(JSON, nullable=True, default=None)
    counts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outcomes: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True, default=None)
    trend_outcomes: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True, default=None)
    missing_fk_targets: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, default=None)
    windows: Mapped[dict[str, dict[str, object]] | None] = mapped_column(
        JSON, nullable=True, default=None
    )
    reflected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class DatasourceSignalsRow(InvestigationsBase):
    """Live liveness signal. One row per verified (tenant_id, datasource_id).

    Stamped by the poller each tick and by the verify route on a passing
    probe; rows for unenrolled targets are reconciled away by the tick.
    Absence of a row means unverified, never an error.
    """

    __tablename__ = "datasource_signals"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "datasource_id",
            name="uq_signals_tenant_source",
        ),
        Index(
            "ix_signals_tenant_source",
            "tenant_id",
            "datasource_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    datasource_id: Mapped[str] = mapped_column(String(128), nullable=False)
    verified: Mapped[bool] = mapped_column(nullable=False, default=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class DatasourceTableStatRow(InvestigationsBase):
    """One raw poll sample. One row per table per poll tick, janitor-trimmed."""

    __tablename__ = "datasource_table_stats"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "datasource_id",
            "schema_name",
            "table_name",
            "taken_at",
            name="uq_stats_tenant_source_table_taken",
        ),
        Index(
            "ix_stats_tenant_source_table_taken",
            "tenant_id",
            "datasource_id",
            "schema_name",
            "table_name",
            "taken_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    datasource_id: Mapped[str] = mapped_column(String(128), nullable=False)
    schema_name: Mapped[str] = mapped_column(String(128), nullable=False)
    table_name: Mapped[str] = mapped_column(String(128), nullable=False)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    row_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class DatasourceTableFailureRow(InvestigationsBase):
    """One unresolved per-table capture failure. Latest-wins per table.

    One row per (tenant, datasource, qualified key); a later success
    resolves (deletes) the row while attempts and run ids keep the history.
    """

    __tablename__ = "datasource_table_failure"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "datasource_id",
            "qualified_key",
            name="uq_failure_tenant_source_key",
        ),
        Index(
            "ix_failure_tenant_source_key",
            "tenant_id",
            "datasource_id",
            "qualified_key",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    datasource_id: Mapped[str] = mapped_column(String(128), nullable=False)
    qualified_key: Mapped[str] = mapped_column(String(320), nullable=False)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    attempts: Mapped[int] = mapped_column(nullable=False, default=1)
    first_run_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    last_run_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class DiagnosticQueryRow(InvestigationsBase):
    """Banked diagnostic template. Templates only; literal values never persist."""

    __tablename__ = "diagnostic_query_bank"
    __table_args__ = (
        UniqueConstraint("tenant_id", "query_id", name="uq_query_bank_tenant_query"),
        Index("ix_query_bank_tenant_count", "tenant_id", "execution_count"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    query_id: Mapped[str] = mapped_column(String(64), nullable=False)
    template: Mapped[str] = mapped_column(Text, nullable=False)
    tables: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False, default=list)
    dialect: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(String(16), nullable=False)
    execution_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    catalog_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    last_executed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ConfigSnapshotRow(InvestigationsBase):
    """One merged config capture. One row per (tenant, scope, fingerprint).

    Golden is a per-scope pin (`is_golden`); captures start provisional and
    promote only on explicit approval. The janitor sweeps expired rows;
    goldens expire like everything else and fall back to the newest
    provisional when swept.
    """

    __tablename__ = "config_snapshot"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "scope",
            "fingerprint",
            name="uq_config_tenant_scope_fp",
        ),
        Index(
            "ix_config_tenant_scope_taken",
            "tenant_id",
            "scope",
            "captured_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(256), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False, default=list)
    entry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    digests: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False, default=dict)
    is_golden: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


__all__ = [
    "ConfigSnapshotRow",
    "DatasourceCatalogRow",
    "DatasourceSignalsRow",
    "DatasourceTableStatRow",
    "DiagnosticQueryRow",
]
