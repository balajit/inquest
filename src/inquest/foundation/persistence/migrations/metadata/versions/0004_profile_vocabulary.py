"""Add the optional frozen vocabulary block to tenant profiles."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add a nullable vocabulary JSON column; absent means no frozen terms."""
    op.execute(sa.text("ALTER TABLE tenant_profile ADD COLUMN vocabulary JSON NULL"))


def downgrade() -> None:
    """Drop the vocabulary column."""
    op.execute(sa.text("ALTER TABLE tenant_profile DROP COLUMN vocabulary"))
