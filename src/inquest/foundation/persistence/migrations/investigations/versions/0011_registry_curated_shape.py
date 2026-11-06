"""Replace registry description with curated summary shape plus exposed paths.

Adds exposed_paths, summary, responsibilities, workflows; backfills summary
from description; drops description and description_source. Router ranks on
summary; owns plus exposed_paths stay separate mined signals.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add curated shape columns, backfill, drop legacy description columns."""
    op.add_column(
        "repository_registry",
        sa.Column("exposed_paths", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.add_column(
        "repository_registry",
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "repository_registry",
        sa.Column("responsibilities", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "repository_registry",
        sa.Column("workflows", sa.Text(), nullable=False, server_default=""),
    )
    op.execute(sa.text("UPDATE repository_registry SET summary = description"))
    op.drop_column("repository_registry", "description_source")
    op.drop_column("repository_registry", "description")
    op.alter_column("repository_registry", "exposed_paths", server_default=None)
    op.alter_column("repository_registry", "summary", server_default=None)
    op.alter_column("repository_registry", "responsibilities", server_default=None)
    op.alter_column("repository_registry", "workflows", server_default=None)


def downgrade() -> None:
    """Restore description columns, backfill, drop curated shape columns."""
    op.add_column(
        "repository_registry",
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "repository_registry",
        sa.Column("description_source", sa.String(16), nullable=False, server_default="operator"),
    )
    op.execute(sa.text("UPDATE repository_registry SET description = summary"))
    op.drop_column("repository_registry", "workflows")
    op.drop_column("repository_registry", "responsibilities")
    op.drop_column("repository_registry", "summary")
    op.drop_column("repository_registry", "exposed_paths")
    op.alter_column("repository_registry", "description", server_default=None)
    op.alter_column("repository_registry", "description_source", server_default=None)
