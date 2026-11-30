"""Re-baseline experimental C06 catalog columns in the development schema.

Existing experimental query-bank rows are intentionally not backfilled: their
catalog-wide validity cannot be converted into a complete dependency envelope.
The development database must be recreated or cleared before applying this
head migration; runtime code has no legacy-shape reader.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Drop obsolete columns; no compatibility reader is retained."""
    op.drop_column("datasource_catalog_snapshot", "fingerprint")
    op.drop_column("diagnostic_query_bank", "catalog_hash")
    op.add_column(
        "diagnostic_query_bank",
        sa.Column("dependencies", sa.JSON(), nullable=False, server_default="{}"),
    )
    op.alter_column("diagnostic_query_bank", "dependencies", server_default=None)


def downgrade() -> None:
    """Restore the prior experimental columns for migration tooling only."""
    op.add_column(
        "datasource_catalog_snapshot",
        sa.Column("fingerprint", sa.String(64), nullable=True),
    )
    op.add_column(
        "diagnostic_query_bank",
        sa.Column("catalog_hash", sa.String(64), nullable=True),
    )
    op.drop_column("diagnostic_query_bank", "dependencies")
