"""Pooled engines. One AsyncEngine per process per database; sessions check out."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from inquest.foundation.logging import get_logger
from inquest.foundation.persistence.config import DatabaseName, PersistenceConfig
from inquest.foundation.resiliency import NotConfiguredError

logger = get_logger(__name__)

_POOL: EnginePool | None = None


def _make_engine(dsn: str, pool_size: int, pool_max_overflow: int) -> AsyncEngine:
    """Postgres gets a sized QueuePool; other drivers take their defaults."""
    if dsn.startswith("postgresql"):
        return create_async_engine(dsn, pool_size=pool_size, max_overflow=pool_max_overflow)
    return create_async_engine(dsn)


class EnginePool:
    """Holds both engines and mints sessions. Repositories take sessions."""

    def __init__(
        self,
        metadata_dsn: str,
        investigations_dsn: str,
        pool_size: int = 5,
        pool_max_overflow: int = 5,
    ) -> None:
        self._engines: dict[DatabaseName, AsyncEngine] = {
            DatabaseName.METADATA: _make_engine(metadata_dsn, pool_size, pool_max_overflow),
            DatabaseName.INVESTIGATIONS: _make_engine(
                investigations_dsn, pool_size, pool_max_overflow
            ),
        }
        self._sessions: dict[DatabaseName, async_sessionmaker[AsyncSession]] = {
            name: async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            for name, engine in self._engines.items()
        }

    def engine(self, name: DatabaseName) -> AsyncEngine:
        """Return the pooled engine. Introspection and migrations only."""
        return self._engines[name]

    @asynccontextmanager
    async def session(self, name: DatabaseName) -> AsyncIterator[AsyncSession]:
        """Check out one session. Caller owns commit or rollback."""
        async with self._sessions[name]() as session:
            yield session

    async def dispose(self) -> None:
        """Close both engines. Teardown only."""
        for engine in self._engines.values():
            await engine.dispose()


def init_pool(config: PersistenceConfig) -> EnginePool:
    """Build the process pool from boot config. Bootstrap calls this once."""
    global _POOL
    _POOL = EnginePool(
        metadata_dsn=config.metadata_dsn.get_secret_value(),
        investigations_dsn=config.investigations_dsn.get_secret_value(),
        pool_size=config.pool_size,
        pool_max_overflow=config.pool_max_overflow,
    )
    logger.info(
        "engine pool initialized databases=metadata,investigations pool_size=%d",
        config.pool_size,
    )
    return _POOL


def get_pool() -> EnginePool:
    """Return the process pool. Raises when bootstrap has not run."""
    if _POOL is None:
        logger.error("engine pool missing hint=bootstrap must call init_pool")
        raise NotConfiguredError("engine pool not initialized; bootstrap must call init_pool")
    return _POOL


def reset_pool() -> None:
    """Drop the process pool. Tests only."""
    global _POOL
    _POOL = None
