"""Application org: which provider org a profile's repos belong to.

The org is a plain name, never a secret; it defaults the org-capture scope
and disambiguates same-named repos across providers. Empty means the profile
never recorded one.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the org name column to application profiles."""
    op.add_column(
        "application_profile",
        sa.Column("org", sa.String(128), nullable=False, server_default=""),
    )


def downgrade() -> None:
    """Drop the org name column."""
    op.drop_column("application_profile", "org")
