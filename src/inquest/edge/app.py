"""Edge app factory. Prebuilt port implementations in, ready FastAPI app out.

Services are constructor arguments, never globals: each test spins the exact
wiring variant it needs (AllowAll vs DenyAll grants, live vs stubbed
adapters). The checkout root is server configuration, not request data.
"""

from __future__ import annotations

from fastapi import FastAPI

from inquest.edge.deps import EdgeServices
from inquest.edge.errors import register_exception_handlers
from inquest.edge.routes_gateway import router
from inquest.foundation.logging import get_logger

logger = get_logger(__name__)


def create_app(services: EdgeServices) -> FastAPI:
    """Build the app with routes wired to the given services. Call once per variant."""
    app = FastAPI(title="Inquest Edge")
    app.state.services = services
    register_exception_handlers(app)
    app.include_router(router)
    logger.info(
        "edge app built routes=healthz,code.search,logs.search,catalog.capture,evidence.retrieve"
    )
    return app
