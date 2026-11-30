"""Turn classification on the turn record.

Adds a nullable classification column to reasoning_turn so resubmitted
turns return the recorded classification without recompute. Existing
rows read back with no classification.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the nullable classification column."""
    op.add_column("reasoning_turn", sa.Column("classification", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Drop the classification column."""
    op.drop_column("reasoning_turn", "classification")
