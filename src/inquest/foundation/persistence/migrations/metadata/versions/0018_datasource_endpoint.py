"""Tenant datasource endpoint split: host, port, database, and TLS live here.

Auth stays in the credential store; the row names where to connect. Empty
endpoint fields mean legacy: the connection is parsed out of the stored
credential DSN instead. Existing rows read back with empty endpoints.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add endpoint columns to the tenant datasource row."""
    op.add_column(
        "tenant_datasource",
        sa.Column("host", sa.String(256), nullable=False, server_default=""),
    )
    op.add_column(
        "tenant_datasource",
        sa.Column("port", sa.String(16), nullable=False, server_default=""),
    )
    op.add_column(
        "tenant_datasource",
        sa.Column("database", sa.String(256), nullable=False, server_default=""),
    )
    op.add_column(
        "tenant_datasource",
        sa.Column("tcps", sa.Boolean(), nullable=False, server_default="false"),
    )


def downgrade() -> None:
    """Drop the endpoint columns from the tenant datasource row."""
    op.drop_column("tenant_datasource", "tcps")
    op.drop_column("tenant_datasource", "database")
    op.drop_column("tenant_datasource", "port")
    op.drop_column("tenant_datasource", "host")
