"""Add audit log. Fixture input for mapping extraction."""


def upgrade():
    """Create the audit table."""
    op.create_table("audit_log")
