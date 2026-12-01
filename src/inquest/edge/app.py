"""Edge app factory. Prebuilt port implementations in, ready FastAPI app out.

Services are constructor arguments, never globals: each test spins the exact
wiring variant it needs (AllowAll vs DenyAll grants, live vs stubbed
adapters). The checkout root is server configuration, not request data.
"""

from __future__ import annotations

from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware

from inquest.edge.config import EdgeConfig
from inquest.edge.deps import EdgeServices
from inquest.edge.enforcement import EnforcementMiddleware, SessionState
from inquest.edge.errors import register_exception_handlers
from inquest.edge.operator_deps import BffServices, OperatorServices
from inquest.edge.routes_agent_chat import router as agent_chat_router
from inquest.edge.routes_bff import router as bff_router
from inquest.edge.routes_gateway import router
from inquest.edge.routes_operator import router as operator_router
from inquest.foundation.logging import get_logger

logger = get_logger(__name__)


class _TestSessionMiddleware(BaseHTTPMiddleware):
    """Inject a caller-supplied session for local integration harnesses."""

    def __init__(self, app, session: SessionState) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self._session = session

    async def dispatch(self, request, call_next):  # type: ignore[no-untyped-def]
        request.state.session = self._session
        return await call_next(request)


def create_app(
    services: EdgeServices,
    operator_services: OperatorServices | None = None,
    bff_services: BffServices | None = None,
    enforce_auth: bool = True,
    test_session: SessionState | None = None,
    edge_config: EdgeConfig | None = None,
) -> FastAPI:
    """Build the app with routes wired to the given services.

    Auth enforcement remains enabled by default. Local integration fixtures may
    disable the middleware explicitly because they exercise service wiring
    without constructing operator sessions.
    """
    config = edge_config or EdgeConfig()
    app = FastAPI(title="Inquest Edge")
    app.state.services = services
    app.state.operator_services = operator_services
    app.state.bff_services = bff_services
    if test_session is not None:
        app.add_middleware(_TestSessionMiddleware, session=test_session)

    register_exception_handlers(app)
    if enforce_auth:
        app.add_middleware(EnforcementMiddleware)
    app.include_router(router)
    app.include_router(operator_router)
    app.include_router(bff_router)
    if config.scratch_routes_enabled:
        app.include_router(agent_chat_router)
    logger.info(
        "edge app built routes=healthz,code.search,logs.search,catalog.capture,"
        "evidence.retrieve,operator,bff,scratch-agent=%s",
        config.scratch_routes_enabled,
    )
    return app
