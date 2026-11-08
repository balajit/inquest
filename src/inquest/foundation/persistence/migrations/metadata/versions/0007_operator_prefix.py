"""Add the tenant prefix to the operator row.

The operator stamps this prefix onto every tenant id it creates
(`{prefix}{entered}`). Existing rows backfill to empty; new operators must
carry a prefix. The operator table stays outside RLS: it has no tenant_id.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add tenant_prefix to operator with an empty backfill default."""
    op.add_column(
        "operator",
        sa.Column("tenant_prefix", sa.String(64), nullable=False, server_default=""),
    )


def downgrade() -> None:
    """Drop the tenant prefix column."""
    op.drop_column("operator", "tenant_prefix")
