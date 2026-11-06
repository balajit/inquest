"""Create the operator record tables with tenant isolation.

Operator records, application profiles, tenant credentials and keys, and
the append-only profile change log. Every table carries tenant_id and gets
the standard isolation policy; credentials hold ciphertext only.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

_TABLES = (
    "operator_record",
    "application_profile",
    "tenant_key",
    "tenant_credential",
    "profile_change",
)


def _enable_rls(table: str) -> None:
    """PostgreSQL-only: SQLite test databases build from model metadata instead."""
    op.execute(sa.text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            "FOR ALL USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )
    )


def _disable_rls(table: str) -> None:
    op.execute(sa.text(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}"))
    op.execute(sa.text(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY"))


def upgrade() -> None:
    """Create record, application, credential, and change tables, then enforce RLS."""
    op.create_table(
        "operator_record",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("state", sa.String(32), nullable=False, server_default="requested"),
        sa.Column("requester", sa.String(128), nullable=False, server_default=""),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("validation_report", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("probe_evidence", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("approved_revision", sa.String(128), nullable=False, server_default=""),
        sa.Column("reviewer", sa.String(128), nullable=False, server_default=""),
        sa.Column("decision", sa.String(32), nullable=False, server_default=""),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.Index("ix_record_tenant_kind", "tenant_id", "kind"),
        sa.Index("ix_operator_record_tenant_id", "tenant_id"),
    )
    op.create_table(
        "application_profile",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("repos", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("services", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("systems", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("owner_team", sa.String(256), nullable=False, server_default=""),
        sa.Column("contact", sa.String(256), nullable=False, server_default=""),
        sa.Column("revision", sa.String(128), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_application_tenant_name"),
        sa.Index("ix_application_tenant", "tenant_id"),
    )
    op.create_table(
        "tenant_key",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("key_material", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", name="uq_key_tenant"),
        sa.Index("ix_key_tenant", "tenant_id"),
    )
    op.create_table(
        "tenant_credential",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False, server_default=""),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("key_ref", sa.String(128), nullable=False, server_default=""),
        sa.Column("scopes_observed", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_credential_tenant_name"),
        sa.Index("ix_credential_tenant", "tenant_id"),
    )
    op.create_table(
        "profile_change",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("profile_name", sa.String(128), nullable=False),
        sa.Column("field", sa.String(64), nullable=False),
        sa.Column("old_digest", sa.String(128), nullable=False, server_default=""),
        sa.Column("new_digest", sa.String(128), nullable=False, server_default=""),
        sa.Column("operator_record_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("actor", sa.String(128), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.Index("ix_change_tenant_profile", "tenant_id", "profile_name"),
        sa.Index("ix_profile_change_tenant_id", "tenant_id"),
    )
    for table in _TABLES:
        _enable_rls(table)


def downgrade() -> None:
    """Drop the RLS policies, then the operator record tables."""
    for table in reversed(_TABLES):
        _disable_rls(table)
    for table in reversed(
        (
            "operator_record",
            "application_profile",
            "tenant_credential",
            "tenant_key",
            "profile_change",
        )
    ):
        op.drop_table(table)
