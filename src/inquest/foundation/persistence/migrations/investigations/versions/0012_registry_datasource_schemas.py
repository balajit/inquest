"""Registry repo datasource schemas plus explicit finding ignores.

Adds datasource_schemas (datasource id to repo-touched schemas) and
ignored_findings (finding codes the author explicitly ignored), both as
JSON with empty defaults so existing rows read back unchanged.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add datasource mapping and ignore columns with empty defaults."""
    op.add_column(
        "repository_registry",
        sa.Column("datasource_schemas", sa.JSON(), nullable=False, server_default="{}"),
    )
    op.add_column(
        "repository_registry",
        sa.Column("ignored_findings", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.alter_column("repository_registry", "datasource_schemas", server_default=None)
    op.alter_column("repository_registry", "ignored_findings", server_default=None)


def downgrade() -> None:
    """Drop datasource mapping and ignore columns."""
    op.drop_column("repository_registry", "ignored_findings")
    op.drop_column("repository_registry", "datasource_schemas")
