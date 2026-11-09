"""Local credentials on user and operator rows.

Salt plus scrypt hash, attempt counters, lockout stamps, and the per-user
local-disabled cutover flag. Hashes are never mapped into domain models;
a dedicated repository path touches them, user reads never do.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def _credential_columns() -> list[sa.Column[Any]]:
    """Shared credential shape for user and operator rows."""
    return [
        sa.Column("password_salt", sa.String(64), nullable=False, server_default=""),
        sa.Column("password_hash", sa.String(256), nullable=False, server_default=""),
        sa.Column("failed_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("local_disabled", sa.Boolean(), nullable=False, server_default="false"),
    ]


def upgrade() -> None:
    """Add credential columns. Absent hashes fail closed; the flag is explicit."""
    for column in _credential_columns():
        op.add_column("inquest_user", column.copy())
    for column in _credential_columns():
        op.add_column("operator", column.copy())


def downgrade() -> None:
    """Drop credential columns from both tables."""
    for name in (
        "password_salt",
        "password_hash",
        "failed_attempts",
        "locked_until",
        "local_disabled",
    ):
        op.drop_column("operator", name)
    for name in (
        "password_salt",
        "password_hash",
        "failed_attempts",
        "locked_until",
        "local_disabled",
    ):
        op.drop_column("inquest_user", name)
