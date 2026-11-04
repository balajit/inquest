"""Create the investigations outbox table."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create outbox with the tenant idempotency constraint, then enforce RLS."""
    op.create_table(
        "outbox",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("topic", sa.String(128), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_outbox_tenant_key"),
    )
    # PostgreSQL-only: SQLite test databases build from model metadata instead.
    op.execute(sa.text("ALTER TABLE outbox ENABLE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            "CREATE POLICY outbox_tenant_isolation ON outbox "
            "FOR ALL USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )
    )


def downgrade() -> None:
    """Drop the RLS policy, then the outbox table."""
    op.execute(sa.text("DROP POLICY IF EXISTS outbox_tenant_isolation ON outbox"))
    op.execute(sa.text("ALTER TABLE outbox DISABLE ROW LEVEL SECURITY"))
    op.drop_table("outbox")
