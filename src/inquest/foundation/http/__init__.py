"""Http: pooled singleton clients with deadlines. Fail-closed typed misses."""

from inquest.foundation.http.config import HttpConfig
from inquest.foundation.http.core.blocking import run_blocking, shutdown_bridge
from inquest.foundation.http.core.fetch import fetch
from inquest.foundation.http.core.pool import (
    ClientPool,
    close_all,
    get_client,
    init_pool,
    reset_pool,
)

__all__ = [
    "ClientPool",
    "HttpConfig",
    "close_all",
    "fetch",
    "get_client",
    "init_pool",
    "reset_pool",
    "run_blocking",
    "shutdown_bridge",
]
