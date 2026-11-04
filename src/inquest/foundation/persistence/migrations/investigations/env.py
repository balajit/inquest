"""Investigations chain env. URL comes from the operator environment, never the repo."""

from __future__ import annotations

import asyncio
import os

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from inquest.foundation.persistence.core.base import InvestigationsBase

config = context.config
config.set_main_option("sqlalchemy.url", os.environ["INQUEST_PERSISTENCE_INVESTIGATIONS_DSN"])

target_metadata = InvestigationsBase.metadata


def run_migrations_offline() -> None:
    """Emit SQL without connecting."""
    context.configure(url=config.get_main_option("sqlalchemy.url"), target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


def _run_with_connection(connection: Connection) -> None:
    """Run the chain inside one synchronous migration connection."""
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Apply against the investigations database with an asyncio-compatible engine."""
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async def _apply() -> None:
        async with connectable.connect() as connection:
            await connection.run_sync(_run_with_connection)
        await connectable.dispose()

    asyncio.run(_apply())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
