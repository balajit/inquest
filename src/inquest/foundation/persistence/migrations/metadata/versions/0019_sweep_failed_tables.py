"""Sweep failure count alongside the run handle.

Adds a failed_tables counter to datasource_sweep_run so post-restart status
reads report failures without replaying the ledger. Old rows read back as
zero failures.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the failed-tables counter."""
    op.add_column(
        "datasource_sweep_run",
        sa.Column("failed_tables", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    """Drop the failed-tables counter."""
    op.drop_column("datasource_sweep_run", "failed_tables")
