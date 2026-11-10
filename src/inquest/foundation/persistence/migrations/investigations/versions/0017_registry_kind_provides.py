"""Repository kind plus provides: service/library split without fallbacks.

Empty services/datasources are now legal proven-empty values, so the
phantom slug/canonical fallbacks have no column to hide in. kind rides a
nullable String column: null marks pre-kind rows, which the repository
grandfathers (service iff services non-empty). provides defaults to an
empty array; pre-change rows carry none.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add kind plus provides to the registry row."""
    op.add_column(
        "repository_registry",
        sa.Column("kind", sa.String(16), nullable=True),
    )
    op.add_column(
        "repository_registry",
        sa.Column("provides", sa.JSON(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    """Drop provides plus kind from the registry row."""
    op.drop_column("repository_registry", "provides")
    op.drop_column("repository_registry", "kind")
