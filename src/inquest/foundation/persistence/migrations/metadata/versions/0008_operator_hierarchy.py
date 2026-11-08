"""Tie tenants and users to their owning operator.

The prefix convention on tenant ids is not a relation: these columns make
Operator -> tenants and Operator -> users answerable from the schema. The
tenant contact feeds the HITL fallback chain (user -> tenant -> operator).
Columns land nullable-safe with an empty backfill default; enforcement lives
in the repositories, which fail closed on empty operator ids.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add operator links plus the tenant contact."""
    op.add_column(
        "tenant",
        sa.Column("operator_id", sa.String(128), nullable=False, server_default=""),
    )
    op.add_column(
        "tenant",
        sa.Column("contact", sa.String(256), nullable=False, server_default=""),
    )
    op.create_index("ix_tenant_operator_id", "tenant", ["operator_id"])
    op.add_column(
        "inquest_user",
        sa.Column("operator_id", sa.String(128), nullable=False, server_default=""),
    )
    op.create_index("ix_inquest_user_operator_id", "inquest_user", ["operator_id"])


def downgrade() -> None:
    """Drop the hierarchy columns and their indexes."""
    op.drop_index("ix_inquest_user_operator_id", table_name="inquest_user")
    op.drop_column("inquest_user", "operator_id")
    op.drop_index("ix_tenant_operator_id", table_name="tenant")
    op.drop_column("tenant", "contact")
    op.drop_column("tenant", "operator_id")
