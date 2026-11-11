"""Per-table capture failure ledger.

Creates datasource_table_failure (one unresolved row per failed table,
latest-wins with attempt history) with the tenant-isolation RLS policy.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

_TABLE = "datasource_table_failure"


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
    """Create the failure ledger table with RLS."""
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("datasource_id", sa.String(128), nullable=False),
        sa.Column("qualified_key", sa.String(320), nullable=False),
        sa.Column("stage", sa.String(32), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("reason", sa.String(256), nullable=False, server_default=""),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("first_run_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("last_run_id", sa.String(64), nullable=False, server_default=""),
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
            "qualified_key",
            name="uq_failure_tenant_source_key",
        ),
    )
    op.create_index(
        "ix_failure_tenant_source_key",
        _TABLE,
        ["tenant_id", "datasource_id", "qualified_key"],
    )
    _enable_rls(_TABLE)


def downgrade() -> None:
    """Drop the failure ledger table with its policy."""
    op.drop_index("ix_failure_tenant_source_key", table_name=_TABLE)
    _disable_rls(_TABLE)
    op.drop_table(_TABLE)
