"""Catalog count signals alongside the structural snapshot.

Adds counts (qualified table to row count), counts_at (when counts were taken),
outcomes (qualified table to non-OK per-object outcome), and missing_fk_targets
(dangling foreign-key targets), all nullable so existing rows read back unchanged.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add count-signal columns with no defaults; existing rows stay NULL."""
    op.add_column("datasource_catalog_snapshot", sa.Column("counts", sa.JSON(), nullable=True))
    op.add_column(
        "datasource_catalog_snapshot",
        sa.Column("counts_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("datasource_catalog_snapshot", sa.Column("outcomes", sa.JSON(), nullable=True))
    op.add_column(
        "datasource_catalog_snapshot", sa.Column("missing_fk_targets", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    """Drop count-signal columns."""
    op.drop_column("datasource_catalog_snapshot", "missing_fk_targets")
    op.drop_column("datasource_catalog_snapshot", "outcomes")
    op.drop_column("datasource_catalog_snapshot", "counts_at")
    op.drop_column("datasource_catalog_snapshot", "counts")
