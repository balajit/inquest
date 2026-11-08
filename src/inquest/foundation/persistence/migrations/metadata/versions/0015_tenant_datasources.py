"""Tenant datasource catalog: shared store definitions, like tokens.

One row per (tenant, datasource_id): dialect, credential reference,
approved scope, verified flag. Secrets stay in the credential store.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the tenant datasource catalog table."""
    op.create_table(
        "tenant_datasource",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("datasource_id", sa.String(128), nullable=False),
        sa.Column("dialect", sa.String(16), nullable=False, server_default="postgresql"),
        sa.Column("credential", sa.String(128), nullable=False, server_default=""),
        sa.Column("schemas", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("tables", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "datasource_id", name="uq_datasource_tenant_name"),
    )
    op.create_index("ix_datasource_tenant", "tenant_datasource", ["tenant_id"])


def downgrade() -> None:
    """Drop the tenant datasource catalog table."""
    op.drop_index("ix_datasource_tenant", table_name="tenant_datasource")
    op.drop_table("tenant_datasource")
