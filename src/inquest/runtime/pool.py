"""Pooled singleton search clients. One client per name per process."""

from __future__ import annotations

from collections.abc import Callable

from elasticsearch import AsyncElasticsearch

from inquest.foundation.logging import get_logger
from inquest.runtime.config import RuntimeConfig

logger = get_logger(__name__)

_CLIENTS: dict[str, AsyncElasticsearch] = {}


def _split_hosts(hosts: str) -> list[str]:
    return [part.strip() for part in hosts.split(",") if part.strip()]


class ElasticPool:
    """Holds named search clients. Callers borrow, never construct."""

    def __init__(self, config: RuntimeConfig | None = None) -> None:
        self._config = config or RuntimeConfig()

    def client(
        self,
        name: str,
        factory: Callable[[], AsyncElasticsearch] | None = None,
    ) -> AsyncElasticsearch:
        """Return the named client, creating it once. Factory is test-only."""
        if name not in _CLIENTS:
            if factory is not None:
                _CLIENTS[name] = factory()
            else:
                api_key = self._config.api_key
                _CLIENTS[name] = AsyncElasticsearch(
                    _split_hosts(self._config.hosts),
                    api_key=api_key.get_secret_value() if api_key is not None else None,
                    request_timeout=self._config.request_timeout_s,
                )
            logger.info(
                "search client initialized name=%s host_count=%d",
                name,
                len(_split_hosts(self._config.hosts)),
            )
        return _CLIENTS[name]

    async def close_all(self) -> None:
        """Close every pooled client. Teardown only."""
        count = len(_CLIENTS)
        while _CLIENTS:
            _, client = _CLIENTS.popitem()
            await client.close()
        logger.info("search clients closed count=%d", count)


_POOL: ElasticPool | None = None


def init_pool(config: RuntimeConfig | None = None) -> ElasticPool:
    """Build the process pool. Bootstrap calls this once."""
    global _POOL
    _POOL = ElasticPool(config)
    return _POOL


def get_client(
    name: str, factory: Callable[[], AsyncElasticsearch] | None = None
) -> AsyncElasticsearch:
    """Borrow the named client, initializing the default pool on first use."""
    global _POOL
    if _POOL is None:
        _POOL = ElasticPool()
    return _POOL.client(name, factory=factory)


async def close_all() -> None:
    """Close every pooled client. Teardown only."""
    if _POOL is not None:
        await _POOL.close_all()


def reset_pool() -> None:
    """Drop the process pool without closing. Tests only."""
    _CLIENTS.clear()
    global _POOL
    _POOL = None
