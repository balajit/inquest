"""Create the C06 diagnostic query bank table with tenant isolation."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_TABLES = ("diagnostic_query_bank",)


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
    """Create the diagnostic query bank table, then enforce RLS."""
    op.create_table(
        "diagnostic_query_bank",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("query_id", sa.String(64), nullable=False),
        sa.Column("template", sa.Text(), nullable=False),
        sa.Column("tables", sa.JSON(), nullable=False),
        sa.Column("dialect", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(16), nullable=False),
        sa.Column("execution_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("catalog_hash", sa.String(64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("last_executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "query_id", name="uq_query_bank_tenant_query"),
        sa.Index("ix_query_bank_tenant_count", "tenant_id", "execution_count"),
    )
    for table in _TABLES:
        _enable_rls(table)


def downgrade() -> None:
    """Drop the RLS policy, then the diagnostic query bank table."""
    for table in reversed(_TABLES):
        _disable_rls(table)
    for table in reversed(_TABLES):
        op.drop_table(table)
