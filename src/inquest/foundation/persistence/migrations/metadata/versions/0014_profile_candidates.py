"""Profile repo candidates: enumerated org repos with selection and stage.

One row per (profile, repo). Enumeration snapshots, admin selection, and
processing stages persist here; captured evidence stays in the registry.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the candidate table with its profile-plus-repo identity."""
    op.create_table(
        "profile_repo_candidate",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("profile_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("repo_root", sa.String(320), nullable=False),
        sa.Column("display_root", sa.String(512), nullable=False, server_default=""),
        sa.Column("org", sa.String(128), nullable=False, server_default=""),
        sa.Column("remote_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("selected", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("stage", sa.String(16), nullable=False, server_default="known"),
        sa.Column("outcome", sa.String(16), nullable=False, server_default=""),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "enumerated_at",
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
        sa.UniqueConstraint("profile_id", "repo_root", name="uq_candidate_profile_repo"),
    )
    op.create_index("ix_candidate_tenant", "profile_repo_candidate", ["tenant_id"])
    op.create_index("ix_candidate_profile", "profile_repo_candidate", ["profile_id"])
    op.create_index("ix_candidate_org", "profile_repo_candidate", ["org"])


def downgrade() -> None:
    """Drop the candidate table and its indexes."""
    op.drop_index("ix_candidate_org", table_name="profile_repo_candidate")
    op.drop_index("ix_candidate_profile", table_name="profile_repo_candidate")
    op.drop_index("ix_candidate_tenant", table_name="profile_repo_candidate")
    op.drop_table("profile_repo_candidate")
