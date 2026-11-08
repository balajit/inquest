"""Operator SSO: per-operator provider config, root subject binding, secret store.

SSO is data, not environment: kind/issuer/client live on the operator row,
the bound root subject alongside them, and the client secret in its own
envelope-keyed table mirroring tenant_credential. Null kind means
unconfigured; every SSO endpoint fails closed without it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add SSO columns plus the operator secret envelope tables."""
    op.add_column("operator", sa.Column("sso_kind", sa.String(16), nullable=True))
    op.add_column(
        "operator", sa.Column("sso_issuer", sa.String(512), nullable=False, server_default="")
    )
    op.add_column(
        "operator",
        sa.Column("sso_client_id", sa.String(256), nullable=False, server_default=""),
    )
    op.add_column(
        "operator",
        sa.Column("sso_tenant_hint", sa.String(128), nullable=False, server_default=""),
    )
    op.add_column("operator", sa.Column("external_subject", sa.String(256), nullable=True))
    op.add_column("operator", sa.Column("external_issuer", sa.String(512), nullable=True))
    op.create_unique_constraint(
        "uq_operator_external", "operator", ["external_subject", "external_issuer"]
    )
    op.create_table(
        "operator_key",
        sa.Column("operator_id", sa.String(128), nullable=False),
        sa.Column("key_material", sa.LargeBinary, nullable=False),
        sa.PrimaryKeyConstraint("operator_id"),
    )
    op.create_table(
        "operator_secret",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("operator_id", sa.String(128), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary, nullable=False),
        sa.Column("key_ref", sa.String(128), nullable=False, server_default=""),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("operator_id", "name", name="uq_operator_secret_name"),
    )
    op.create_index("ix_operator_secret_operator", "operator_secret", ["operator_id"])


def downgrade() -> None:
    """Drop the secret tables, the binding constraint, then the SSO columns."""
    op.drop_index("ix_operator_secret_operator", table_name="operator_secret")
    op.drop_table("operator_secret")
    op.drop_table("operator_key")
    op.drop_constraint("uq_operator_external", "operator", type_="unique")
    for name in (
        "external_issuer",
        "external_subject",
        "sso_tenant_hint",
        "sso_client_id",
        "sso_issuer",
        "sso_kind",
    ):
        op.drop_column("operator", name)
