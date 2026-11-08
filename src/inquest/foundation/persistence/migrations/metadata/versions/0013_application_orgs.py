"""Application orgs: profiles span providers, so one org is not enough.

Replaces the single org name with a JSON list. Claimed orgs group the
profile's repos in the UI and default the org-capture scope picker.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Swap the org name column for an org list."""
    op.add_column(
        "application_profile",
        sa.Column("orgs", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.drop_column("application_profile", "org")


def downgrade() -> None:
    """Restore the single org name column."""
    op.add_column(
        "application_profile",
        sa.Column("org", sa.String(128), nullable=False, server_default=""),
    )
    op.drop_column("application_profile", "orgs")
