"""Live liveness signals alongside the snapshot.

Creates datasource_signals: one row per verified (tenant_id, datasource_id)
stamped by the poller each tick and by the verify route on a passing probe.
The loop reads this table plus snapshot windows through the agent-side port;
absence of a row means unverified, never an error.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

_TABLE = "datasource_signals"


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
    """Create the signals table with RLS. verified_at is the last stamp."""
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("datasource_id", sa.String(128), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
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
            name="uq_signals_tenant_source",
        ),
    )
    op.create_index(
        "ix_signals_tenant_source",
        _TABLE,
        ["tenant_id", "datasource_id"],
    )
    _enable_rls(_TABLE)


def downgrade() -> None:
    """Drop the signals table with its policy."""
    op.drop_index("ix_signals_tenant_source", table_name=_TABLE)
    _disable_rls(_TABLE)
    op.drop_table(_TABLE)
