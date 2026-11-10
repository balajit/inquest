"""Edge app factory. Prebuilt port implementations in, ready FastAPI app out.

Services are constructor arguments, never globals: each test spins the exact
wiring variant it needs (AllowAll vs DenyAll grants, live vs stubbed
adapters). The checkout root is server configuration, not request data.
"""

from __future__ import annotations

from fastapi import FastAPI

from inquest.edge.deps import EdgeServices
from inquest.edge.enforcement import EnforcementMiddleware
from inquest.edge.errors import register_exception_handlers
from inquest.edge.operator_deps import BffServices, OperatorServices
from inquest.edge.routes_agent_chat import router as agent_chat_router
from inquest.edge.routes_bff import router as bff_router
from inquest.edge.routes_gateway import router
from inquest.edge.routes_operator import router as operator_router
from inquest.foundation.logging import get_logger

logger = get_logger(__name__)


def create_app(
    services: EdgeServices,
    operator_services: OperatorServices | None = None,
    bff_services: BffServices | None = None,
) -> FastAPI:
    """Build the app with routes wired to the given services. Call once per variant."""
    app = FastAPI(title="Inquest Edge")
    app.state.services = services
    app.state.operator_services = operator_services
    app.state.bff_services = bff_services
    register_exception_handlers(app)
    app.add_middleware(EnforcementMiddleware)
    app.include_router(router)
    app.include_router(operator_router)
    app.include_router(bff_router)
    app.include_router(agent_chat_router)
    logger.info(
        "edge app built routes=healthz,code.search,logs.search,catalog.capture,"
        "evidence.retrieve,operator,bff,agent-test"
    )
    return app
