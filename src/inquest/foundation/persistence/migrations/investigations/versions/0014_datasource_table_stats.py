"""Poller samples plus folded snapshot windows.

Creates datasource_table_stats (one raw sample row per table per poll tick,
retention-enforced by the poller janitor) and adds a nullable windows column
to the catalog snapshot for the O(1) folded read path. Column names use
schema_name/table_name: TABLE is reserved in PostgreSQL, so the design's
shorthand shape names are spelled out here.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

_TABLE = "datasource_table_stats"


def _enable_rls(table: str) -> None:
    """PostgreSQL-only: SQLite test databases build from model metadata instead."""
    op.execute(sa.text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            "FOR ALL USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )
    )


def _disable_rls(table: str) -> None:
    op.execute(sa.text(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}"))
    op.execute(sa.text(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY"))


def upgrade() -> None:
    """Create the stats table with RLS; add the snapshot windows column."""
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("datasource_id", sa.String(128), nullable=False),
        sa.Column("schema_name", sa.String(128), nullable=False),
        sa.Column("table_name", sa.String(128), nullable=False),
        sa.Column("taken_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("row_count", sa.BigInteger(), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        # Nullable: the reflect primitive reports counts without per-table
        # timings, and the poller records what the primitive measured.
        sa.Column("duration_ms", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "datasource_id",
            "schema_name",
            "table_name",
            "taken_at",
            name="uq_stats_tenant_source_table_taken",
        ),
    )
    op.create_index(
        "ix_stats_tenant_source_table_taken",
        _TABLE,
        ["tenant_id", "datasource_id", "schema_name", "table_name", "taken_at"],
    )
    _enable_rls(_TABLE)
    op.add_column("datasource_catalog_snapshot", sa.Column("windows", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Drop the windows column, then the stats table with its policy."""
    op.drop_column("datasource_catalog_snapshot", "windows")
    op.drop_index("ix_stats_tenant_source_table_taken", table_name=_TABLE)
    _disable_rls(_TABLE)
    op.drop_table(_TABLE)
