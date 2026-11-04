"""Pooled clients, deadline fetch, and the blocking bridge."""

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
    "close_all",
    "fetch",
    "get_client",
    "init_pool",
    "reset_pool",
    "run_blocking",
    "shutdown_bridge",
]
