"""Create the transient type observation table with tenant isolation.

Rows pin what the iterative discovery loop observed for one corpus digest:
custom types promoted to client-equivalent, how, on which pass, and with what
evidence. Same digest replays recorded rows; a new digest triggers fresh
discovery, and old rows remain as audit history. Observations are data, never
extractor rules.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

_TABLES = ("transient_type_observation",)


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
    """Create the transient type observation table, then enforce RLS."""
    op.create_table(
        "transient_type_observation",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("repo_root", sa.String(512), nullable=False),
        sa.Column("corpus_digest", sa.String(128), nullable=False),
        sa.Column("type_name", sa.String(1024), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("delegate_target", sa.String(1024), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("discovered_pass", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "repo_root",
            "corpus_digest",
            "type_name",
            name="uq_transient_tenant_root_digest_type",
        ),
        sa.Index("ix_transient_tenant_root_digest", "tenant_id", "repo_root", "corpus_digest"),
    )
    for table in _TABLES:
        _enable_rls(table)


def downgrade() -> None:
    """Drop the RLS policy, then the transient type observation table."""
    for table in reversed(_TABLES):
        _disable_rls(table)
    for table in reversed(_TABLES):
        op.drop_table(table)
