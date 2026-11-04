"""Compose the foundations once at boot. Components build on Assembled."""

from __future__ import annotations

from dataclasses import dataclass

from inquest.foundation.http import ClientPool
from inquest.foundation.http import init_pool as init_http_pool
from inquest.foundation.http.config import HttpConfig
from inquest.foundation.logging import LoggingConfig, configure_logging
from inquest.foundation.persistence import EnginePool
from inquest.foundation.persistence import init_pool as init_engine_pool
from inquest.foundation.persistence.config import PersistenceConfig


@dataclass(frozen=True, slots=True)
class Assembled:
    """Live process resources. Pools hold; sessions and calls check out."""

    engines: EnginePool
    clients: ClientPool


def assemble(
    persistence: PersistenceConfig,
    http: HttpConfig | None = None,
    logging: LoggingConfig | None = None,
) -> Assembled:
    """Wire logging, engines, and clients. Call once at boot."""
    configure_logging(logging or LoggingConfig())
    return Assembled(engines=init_engine_pool(persistence), clients=init_http_pool(http))


async def teardown(assembled: Assembled) -> None:
    """Close engines then clients. Teardown only."""
    await assembled.engines.dispose()
    await assembled.clients.close_all()
