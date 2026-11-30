"""Persist closed routing outcomes for empty and failed answers."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the terminal outcome with a safe historical default."""
    op.add_column(
        "routing_decision",
        sa.Column("outcome", sa.String(32), nullable=False, server_default="no_match"),
    )
    op.alter_column("routing_decision", "outcome", server_default=None)


def downgrade() -> None:
    """Remove the outcome column."""
    op.drop_column("routing_decision", "outcome")
