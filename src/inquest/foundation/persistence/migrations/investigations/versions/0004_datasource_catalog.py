"""Rename the C06 datasource universe snapshot table to catalog, preserving RLS."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

_OLD_TABLE = "datasource_universe_snapshot"
_NEW_TABLE = "datasource_catalog_snapshot"
_OLD_POLICY = f"{_OLD_TABLE}_tenant_isolation"
_NEW_POLICY = f"{_NEW_TABLE}_tenant_isolation"
_OLD_UNIQUE = "uq_universe_tenant_source"
_NEW_UNIQUE = "uq_catalog_tenant_source"
_OLD_INDEX = "ix_universe_tenant_source"
_NEW_INDEX = "ix_catalog_tenant_source"
_OLD_PKEY = "datasource_universe_snapshot_pkey"
_NEW_PKEY = "datasource_catalog_snapshot_pkey"


def upgrade() -> None:
    """Rename the table, constraints, index, and RLS policy to catalog names."""
    op.execute(sa.text(f"ALTER TABLE {_OLD_TABLE} RENAME TO {_NEW_TABLE}"))
    op.execute(
        sa.text(f"ALTER TABLE {_NEW_TABLE} RENAME CONSTRAINT {_OLD_UNIQUE} TO {_NEW_UNIQUE}")
    )
    op.execute(sa.text(f"ALTER INDEX {_OLD_INDEX} RENAME TO {_NEW_INDEX}"))
    op.execute(sa.text(f"ALTER TABLE {_NEW_TABLE} RENAME CONSTRAINT {_OLD_PKEY} TO {_NEW_PKEY}"))
    op.execute(sa.text(f"DROP POLICY IF EXISTS {_OLD_POLICY} ON {_NEW_TABLE}"))
    op.execute(
        sa.text(
            f"CREATE POLICY {_NEW_POLICY} ON {_NEW_TABLE} "
            "FOR ALL USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )
    )


def downgrade() -> None:
    """Rename the table, constraints, index, and RLS policy back to universe names."""
    op.execute(sa.text(f"DROP POLICY IF EXISTS {_NEW_POLICY} ON {_NEW_TABLE}"))
    op.execute(sa.text(f"ALTER TABLE {_NEW_TABLE} RENAME CONSTRAINT {_NEW_PKEY} TO {_OLD_PKEY}"))
    op.execute(sa.text(f"ALTER INDEX {_NEW_INDEX} RENAME TO {_OLD_INDEX}"))
    op.execute(
        sa.text(f"ALTER TABLE {_NEW_TABLE} RENAME CONSTRAINT {_NEW_UNIQUE} TO {_OLD_UNIQUE}")
    )
    op.execute(sa.text(f"ALTER TABLE {_NEW_TABLE} RENAME TO {_OLD_TABLE}"))
    op.execute(
        sa.text(
            f"CREATE POLICY {_OLD_POLICY} ON {_OLD_TABLE} "
            "FOR ALL USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )
    )
