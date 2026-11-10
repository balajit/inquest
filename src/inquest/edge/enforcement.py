"""Session enforcement. Middleware validates; routes scope.

Every non-public request carries a session cookie. The middleware verifies
the ticket and the live membership behind it — suspended users and strangers
fail here, never in business logic. Routes then assert scope: the tenant in
the body must equal the session tenant, the operator in the path must own
the session identity. Denials speak the domain AccessReason vocabulary.
"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.base import BaseHTTPMiddleware

from inquest.edge.operator_deps import require_bff_services, require_operator_services
from inquest.operator.auth import AuthDoor, SessionScope, validate_session
from inquest.operator.model import (
    AccessReason,
    OperatorAccessError,
    StandingStatus,
    derive_standing,
)

SESSION_COOKIE = "inquest_session"
PREAUTH_COOKIE = "inquest_preauth"
SIGNUP_COOKIE = "inquest_signup"

_PUBLIC_EXACT = frozenset(
    {
        "/healthz",
        "/openapi.json",
        "/bff/status",
        "/bff/signin",
        "/bff/signup",
        "/bff/signin/sso",
        "/bff/callback",
        "/bff/signup/sso",
        "/bff/signout",
        # Guarded, not open: the tenant switch accepts a session cookie OR a
        # pre-auth ticket and 401s otherwise, so the middleware must let
        # chooser traffic reach its own checks. Same for the choice listing.
        "/bff/session/tenant",
        "/bff/session/choices",
        # TEST-ONLY and deliberately unauthenticated: the agent chat shortcut
        # for provider wiring checks. Remove before any shared deployment.
        "/v1/agent/route",
    }
)
_PUBLIC_PREFIXES = ("/docs", "/redoc")


class SessionState(BaseModel):
    """Who the request acts as. Set by the middleware, read by routes."""

    model_config = ConfigDict(frozen=True)

    user_id: str = Field(description="Acting user, or the operator id for root.")
    tenant_id: str | None = Field(
        default=None, description="Session tenant; None at operator scope."
    )
    scope: SessionScope = Field(default="tenant", description="Control vs data plane.")
    door: AuthDoor = Field(default="local", description="Which door minted the session.")
    is_root: bool = Field(default=False, description="Operator root: structural membership.")


def _denied(status: int, reason: str, message: str) -> JSONResponse:
    """Typed denial. Middleware cannot raise into the app's handlers."""
    return JSONResponse(status_code=status, content={"error": message, "kind": reason})


def is_public(path: str) -> bool:
    """Allowlist: liveness, spec, docs, and the pre-session auth surface."""
    if path in _PUBLIC_EXACT:
        return True
    return path.startswith(_PUBLIC_PREFIXES)


async def load_session(request: Request) -> SessionState | JSONResponse:
    """Validate the session cookie and its live membership. Never raises."""
    try:
        bff = require_bff_services(request)
    except Exception:
        return _denied(503, "not_configured", "auth services not configured")
    raw = request.cookies.get(SESSION_COOKIE, "")
    if not raw:
        return _denied(401, AccessReason.NO_SESSION.value, "no session")
    claims = validate_session(raw, bff.session_secret)
    if claims is None:
        return _denied(401, AccessReason.NO_SESSION.value, "no session")
    if claims.scope == "operator":
        if not claims.is_root:
            return _denied(401, AccessReason.NO_SESSION.value, "no session")
        operator = await bff.operators.get(claims.user_id)
        if operator is None:
            return _denied(401, AccessReason.NO_SESSION.value, "no session")
        return SessionState(
            user_id=claims.user_id,
            tenant_id=None,
            scope="operator",
            door=claims.door,
            is_root=True,
        )
    if claims.tenant_id is None:
        return _denied(401, AccessReason.NO_SESSION.value, "no session")
    if claims.is_root:
        tenant = await bff.tenants.get(claims.tenant_id)
        if tenant is None or tenant.operator_id != claims.user_id:
            return _denied(401, AccessReason.NO_SESSION.value, "no session")
        return SessionState(
            user_id=claims.user_id,
            tenant_id=claims.tenant_id,
            scope="tenant",
            door=claims.door,
            is_root=True,
        )
    try:
        operator_services = require_operator_services(request)
    except Exception:
        return _denied(503, "not_configured", "auth services not configured")
    rows = await operator_services.memberships.list_for_user(claims.user_id)
    live = [row for row in rows if row.tenant_id == claims.tenant_id and row.revoked_at is None]
    if not live:
        standing = derive_standing(claims.user_id, tuple(rows))
        if standing.status is StandingStatus.SUSPENDED:
            return _denied(403, AccessReason.SUSPENDED.value, "suspended")
        return _denied(403, AccessReason.NOT_A_MEMBER.value, "not a member")
    return SessionState(user_id=claims.user_id, tenant_id=claims.tenant_id, door=claims.door)


class EnforcementMiddleware(BaseHTTPMiddleware):
    """Require a live session on every non-public path. See module docstring."""

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        """Validate the session before the route runs. Public paths pass through."""
        if is_public(request.url.path):
            return await call_next(request)
        session = await load_session(request)
        if isinstance(session, JSONResponse):
            return session
        request.state.session = session
        return await call_next(request)


def require_session(request: Request) -> SessionState:
    """Read the middleware-attached session. Fails closed when absent."""
    session = getattr(request.state, "session", None)
    if not isinstance(session, SessionState):
        raise OperatorAccessError(AccessReason.NO_SESSION)
    return session


def require_tenant(request: Request, tenant_id: str) -> SessionState:
    """Scope check: the body tenant must equal the session tenant.

    Operator-scoped sessions carry no tenant, so they always fail here —
    the control plane never touches the data plane.
    """
    session = require_session(request)
    if session.scope != "tenant" or session.tenant_id != tenant_id:
        raise OperatorAccessError(AccessReason.TENANT_MISMATCH)
    return session


async def require_operator(request: Request, operator_id: str) -> SessionState:
    """Scope check: the session identity must belong to the path operator."""
    session = require_session(request)
    if session.is_root:
        if session.user_id != operator_id:
            raise OperatorAccessError(AccessReason.OPERATOR_MISMATCH)
        return session
    services = require_operator_services(request)
    user = await services.users.get(session.user_id)
    if user is None or user.operator_id != operator_id:
        raise OperatorAccessError(AccessReason.OPERATOR_MISMATCH)
    return session


def require_actor(request: Request, claimed_id: str) -> SessionState:
    """Audit binding: non-root sessions may only act as themselves."""
    session = require_session(request)
    if session.is_root or session.user_id == claimed_id:
        return session
    raise OperatorAccessError(AccessReason.NOT_A_MEMBER)


__all__ = [
    "EnforcementMiddleware",
    "PREAUTH_COOKIE",
    "SESSION_COOKIE",
    "SIGNUP_COOKIE",
    "SessionState",
    "is_public",
    "load_session",
    "require_actor",
    "require_operator",
    "require_session",
    "require_tenant",
]
