"""Poller-owned trend outcomes alongside the snapshot.

Adds a nullable trend_outcomes column to the catalog snapshot. Capture owns
the outcomes column and preserves this one on every rewrite; only the count
fold writes it. Existing rows read back with no trends.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the nullable trend-outcomes column."""
    op.add_column(
        "datasource_catalog_snapshot", sa.Column("trend_outcomes", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    """Drop the trend-outcomes column."""
    op.drop_column("datasource_catalog_snapshot", "trend_outcomes")
