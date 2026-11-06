"""Create the repository registry table with tenant isolation.

One row per tenant repo: curated identity (name, services, datasources, owns,
aliases, description) plus mined connections with evidence. Onboarding upserts
by natural key; description or connection edits move the digests.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_TABLES = ("repository_registry",)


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
    """Create the repository registry table, then enforce RLS."""
    op.create_table(
        "repository_registry",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("repo_root", sa.String(512), nullable=False),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("services", sa.JSON(), nullable=False),
        sa.Column("external_services", sa.JSON(), nullable=False),
        sa.Column("datasources", sa.JSON(), nullable=False),
        sa.Column("owns", sa.JSON(), nullable=False),
        sa.Column("aliases", sa.JSON(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("description_source", sa.String(16), nullable=False),
        sa.Column("inventory_digest", sa.String(128), nullable=False),
        sa.Column("registry_digest", sa.String(128), nullable=False),
        sa.Column("source_revision", sa.String(128), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "repo_root", name="uq_registry_tenant_root"),
        sa.Index("ix_registry_tenant_root", "tenant_id", "repo_root"),
    )
    for table in _TABLES:
        _enable_rls(table)


def downgrade() -> None:
    """Drop the RLS policy, then the repository registry table."""
    for table in reversed(_TABLES):
        _disable_rls(table)
    for table in reversed(_TABLES):
        op.drop_table(table)
