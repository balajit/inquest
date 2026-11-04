"""Pooled singleton clients. One AsyncClient per name per process."""

from __future__ import annotations

import httpx

from inquest.foundation.http.config import HttpConfig
from inquest.foundation.logging import get_logger

logger = get_logger(__name__)

_CLIENTS: dict[str, httpx.AsyncClient] = {}


class ClientPool:
    """Holds named singleton clients. Callers borrow, never construct."""

    def __init__(self, config: HttpConfig | None = None) -> None:
        self._config = config or HttpConfig()

    def client(
        self, name: str, transport: httpx.AsyncBaseTransport | None = None
    ) -> httpx.AsyncClient:
        """Return the named client, creating it once. Transport is test-only."""
        if name not in _CLIENTS:
            _CLIENTS[name] = httpx.AsyncClient(
                timeout=httpx.Timeout(self._config.default_timeout_s),
                limits=httpx.Limits(
                    max_connections=self._config.max_connections,
                    max_keepalive_connections=self._config.max_keepalive,
                ),
                transport=transport,
            )
            logger.info("http client initialized name=%s", name)
        return _CLIENTS[name]

    async def close_all(self) -> None:
        """Close every pooled client. Teardown only."""
        count = len(_CLIENTS)
        while _CLIENTS:
            _, client = _CLIENTS.popitem()
            await client.aclose()
        logger.info("http clients closed count=%d", count)


_POOL: ClientPool | None = None


def init_pool(config: HttpConfig | None = None) -> ClientPool:
    """Build the process pool. Bootstrap calls this once."""
    global _POOL
    _POOL = ClientPool(config)
    return _POOL


def get_client(name: str, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """Borrow the named client, initializing the default pool on first use."""
    global _POOL
    if _POOL is None:
        _POOL = ClientPool()
    return _POOL.client(name, transport=transport)


async def close_all() -> None:
    """Close every pooled client. Teardown only."""
    if _POOL is not None:
        await _POOL.close_all()


def reset_pool() -> None:
    """Drop the process pool without closing. Tests only."""
    _CLIENTS.clear()
    global _POOL
    _POOL = None
