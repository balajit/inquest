"""Per-datasource stats-poller opt-out.

Adds a nullable stats_polling_disabled flag to tenant_datasource. NULL means
the datasource polls once verified and swept; TRUE opts it out. Nullable (not
server-defaulted) so existing rows need no backfill and read back unchanged.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the nullable poller opt-out flag."""
    op.add_column(
        "tenant_datasource",
        sa.Column("stats_polling_disabled", sa.Boolean(), nullable=True),
    )


def downgrade() -> None:
    """Drop the poller opt-out flag."""
    op.drop_column("tenant_datasource", "stats_polling_disabled")
