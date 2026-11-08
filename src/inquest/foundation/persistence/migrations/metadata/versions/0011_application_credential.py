"""Application credential: which stored token a profile uses for provider access.

The credential is a name, not secret material; rotation happens on the
credential row, and profiles point at the new name through the edit route.
Empty means no provider access configured.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the credential name column to application profiles."""
    op.add_column(
        "application_profile",
        sa.Column("credential", sa.String(128), nullable=False, server_default=""),
    )


def downgrade() -> None:
    """Drop the credential name column."""
    op.drop_column("application_profile", "credential")
