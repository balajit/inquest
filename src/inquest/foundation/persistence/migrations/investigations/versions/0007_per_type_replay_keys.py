"""Rename per-type replay keys so no two types share one variable name."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

_RENAMES = (
    (
        "intake_job",
        "idempotency_key",
        "submission_key",
        "uq_job_tenant_key",
        "uq_job_tenant_submission",
    ),
    (
        "reasoning_turn",
        "idempotency_key",
        "turn_key",
        "uq_turn_tenant_key",
        "uq_turn_tenant_turn",
    ),
    (
        "outbox",
        "idempotency_key",
        "outbox_key",
        "uq_outbox_tenant_key",
        "uq_outbox_tenant_outbox",
    ),
)


def upgrade() -> None:
    """Rename replay-key columns and their unique constraints."""
    for table, old_col, new_col, old_uq, new_uq in _RENAMES:
        op.execute(sa.text(f"ALTER TABLE {table} RENAME COLUMN {old_col} TO {new_col}"))
        op.execute(sa.text(f"ALTER TABLE {table} RENAME CONSTRAINT {old_uq} TO {new_uq}"))


def downgrade() -> None:
    """Rename replay-key columns and constraints back."""
    for table, old_col, new_col, old_uq, new_uq in reversed(_RENAMES):
        op.execute(sa.text(f"ALTER TABLE {table} RENAME CONSTRAINT {new_uq} TO {old_uq}"))
        op.execute(sa.text(f"ALTER TABLE {table} RENAME COLUMN {new_col} TO {old_col}"))
