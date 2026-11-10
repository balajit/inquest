"""Durable run tables: sweep plus clone handles for resume.

Re-run resumes from what was already started: the latest row per
(tenant, datasource) or (tenant, repo) is the single-flight key, and a
restart marks running rows interrupted so the next trigger starts fresh.
Tenant isolation rides the tenant_id predicate like candidates; no new
RLS is introduced by this change.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the sweep-run plus clone-run tables with their keys."""
    op.create_table(
        "datasource_sweep_run",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("datasource_id", sa.String(128), nullable=False),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("configuration_key", sa.String(128), nullable=False, server_default=""),
        sa.Column("state", sa.String(16), nullable=False, server_default="running"),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.Column("owners_done", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("owners_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tables_swept", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tables_refused", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("complete", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("truncated", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("idempotency_key", sa.String(128), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", name="uq_sweep_run_id"),
    )
    op.create_index(
        "ix_sweep_run_tenant_datasource",
        "datasource_sweep_run",
        ["tenant_id", "datasource_id"],
    )
    op.create_table(
        "repo_clone_run",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("repo_root", sa.String(320), nullable=False),
        sa.Column("branch", sa.String(128), nullable=False, server_default=""),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("remote_url", sa.String(1024), nullable=False, server_default=""),
        sa.Column("state", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("revision_sha", sa.String(128), nullable=False, server_default=""),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("idempotency_key", sa.String(128), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", name="uq_clone_run_id"),
    )
    op.create_index("ix_clone_run_tenant_repo", "repo_clone_run", ["tenant_id", "repo_root"])


def downgrade() -> None:
    """Drop the run tables and their indexes."""
    op.drop_index("ix_clone_run_tenant_repo", table_name="repo_clone_run")
    op.drop_table("repo_clone_run")
    op.drop_index("ix_sweep_run_tenant_datasource", table_name="datasource_sweep_run")
    op.drop_table("datasource_sweep_run")
