"""Row-level security guard. Postgres enforces; other dialects skip."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

SET_TENANT_SQL = "SET LOCAL app.tenant_id = :tenant_id"


async def set_tenant(session: AsyncSession, tenant_id: str) -> None:
    """Scope the current transaction to the tenant. No-op off Postgres."""
    bind = session.bind
    dialect = getattr(bind, "dialect", None) if bind is not None else None
    if dialect is None or dialect.name != "postgresql":
        return
    await session.execute(text(SET_TENANT_SQL), {"tenant_id": tenant_id})
