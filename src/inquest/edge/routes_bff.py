"""BFF auth routes. Browsers talk here; the SPA never touches provider tokens.

Signup creates the whole estate atomically on an empty database and signs
the admin straight in. Signin accepts either door and branches on live
memberships: none fails closed, one mints a session, several yield a tenant
chooser backed by a short-lived pre-auth ticket. Failures that could
distinguish users share one generic error; lockout and cutover stay distinct.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import SecretStr

from inquest.edge.enforcement import (
    PREAUTH_COOKIE,
    SESSION_COOKIE,
    SIGNUP_COOKIE,
    SessionState,
    load_session,
)
from inquest.edge.models_bff import (
    SessionChoices,
    SessionPayload,
    SigninBody,
    SigninSelection,
    SigninTenantBody,
    SignupBody,
    SignupSsoBody,
    StatusPayload,
    TenantChoice,
)
from inquest.edge.operator_deps import BffServices, require_bff_services
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.operator.auth import (
    AuthDoor,
    LocalCredential,
    SessionScope,
    hash_password,
    locked_out,
    mint_preauth,
    mint_session,
    mint_signup_claims,
    next_attempt_state,
    validate_preauth,
    validate_signup_claims,
    verify_password,
)
from inquest.operator.model import (
    AccessReason,
    Membership,
    MembershipRole,
    Operator,
    OperatorAccessError,
    OperatorUser,
    SsoKind,
)
from inquest.operator.sso import (
    SsoConfig,
    SsoError,
    check_sso_config,
    exchange_code,
    fetch_jwks,
    login_url,
    mint_oauth_state,
    validate_id_token,
    validate_oauth_state,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/bff", tags=["bff"])

_GENERIC = "invalid credentials"
_SSO_CLIENT_SECRET_NAME = "sso-client-secret"
_GOOGLE_ISSUER = "https://accounts.google.com"


async def _resolve_operator_sso(
    services: BffServices, operator: Operator
) -> tuple[SsoConfig, SecretStr | None] | None:
    """Per-operator SSO config plus secret. None when the operator has none."""
    if operator.sso_kind is None:
        return None
    try:
        check_sso_config(
            operator.sso_kind, operator.sso_issuer, operator.sso_client_id, operator.sso_tenant_hint
        )
    except ValueError:
        return None
    issuer = operator.sso_issuer
    if operator.sso_kind is SsoKind.GOOGLE and not issuer:
        issuer = _GOOGLE_ISSUER
    raw = await services.operator_secrets.fetch_plaintext(operator.id, _SSO_CLIENT_SECRET_NAME)
    secret = SecretStr(raw.decode("utf-8")) if raw else None
    if not operator.sso_client_id or secret is None:
        return None
    return (
        SsoConfig(
            issuer=issuer, client_id=operator.sso_client_id, tenant_hint=operator.sso_tenant_hint
        ),
        secret,
    )


def _cookie_kwargs(request: Request, max_age: int) -> dict[str, object]:
    """Cookie attributes. Secure only on https so localhost dev keeps working."""
    return {
        "httponly": True,
        "secure": request.url.scheme == "https",
        "samesite": "lax",
        "path": "/",
        "max_age": max_age,
    }


def _set_session_cookie(
    response: JSONResponse | RedirectResponse,
    request: Request,
    services: BffServices,
    user_id: str,
    tenant_id: str | None,
    door: AuthDoor,
    is_root: bool = False,
    scope: SessionScope = "tenant",
) -> None:
    """Mint and attach a session cookie. Secret comes from the auth bundle."""
    token = mint_session(
        user_id,
        tenant_id,
        door,
        services.session_secret,
        services.session_ttl_s,
        is_root=is_root,
        scope=scope,
    )
    response.set_cookie(SESSION_COOKIE, token, **_cookie_kwargs(request, services.session_ttl_s))  # type: ignore[arg-type]


def _clear_auth_cookies(response: JSONResponse | RedirectResponse) -> None:
    """Drop every auth cookie. Signout and ticket consumption both land here."""
    for name in (SESSION_COOKIE, PREAUTH_COOKIE, SIGNUP_COOKIE):
        response.delete_cookie(name, path="/")


def _invalid() -> JSONResponse:
    """One generic error for unknown user, wrong password, and missing credential."""
    return JSONResponse(status_code=401, content={"error": _GENERIC, "kind": "invalid_credentials"})


def _live_in(rows: list[Membership], tenant_id: str) -> list[Membership]:
    """Live memberships in one tenant. Revoked rows audit, never authorize."""
    return [row for row in rows if row.tenant_id == tenant_id and row.revoked_at is None]


async def _session_payload(
    services: BffServices,
    user_id: str,
    tenant_id: str | None,
    is_root: bool,
    scope: SessionScope = "tenant",
) -> dict[str, object]:
    """Session payload: identity plus scope, plus admin/default flags in a tenant."""
    if scope == "operator":
        operator = await services.operators.get(user_id)
        return {
            "user_id": user_id,
            "tenant_id": None,
            "scope": "operator",
            "is_default_tenant": False,
            "is_root": True,
            "is_admin": True,
            "display_name": operator.display_name if operator else "",
        }
    assert tenant_id is not None
    if is_root:
        operator = await services.operators.get(user_id)
        return {
            "user_id": user_id,
            "tenant_id": tenant_id,
            "scope": "tenant",
            "is_default_tenant": True,
            "is_root": True,
            "is_admin": True,
            "display_name": operator.display_name if operator else "",
        }
    user = await services.users.get(user_id)
    rows = await services.memberships.list_for_user(user_id)
    live = [row for row in rows if row.tenant_id == tenant_id and row.revoked_at is None]
    return {
        "user_id": user_id,
        "tenant_id": tenant_id,
        "scope": "tenant",
        "is_default_tenant": any(row.is_default for row in live),
        "is_root": False,
        "is_admin": any(row.is_admin is MembershipRole.ADMIN for row in live),
        "display_name": user.display_name if user else "",
    }


async def _try_local(
    password: str,
    credential: LocalCredential | None,
    record_attempt: Callable[[int, datetime | None], Coroutine[object, object, object]],
) -> Literal["ok", "invalid", "locked", "disabled"]:
    """One local check. Unknown, missing, and wrong share 'invalid'."""
    if credential is None or not credential.hash_hex:
        return "invalid"
    if credential.local_disabled:
        return "disabled"
    if locked_out(credential):
        return "locked"
    if not verify_password(password, credential):
        attempts, locked_until = next_attempt_state(True, credential)
        await record_attempt(attempts, locked_until)
        return "invalid"
    attempts, locked_until = next_attempt_state(False, credential)
    await record_attempt(attempts, locked_until)
    return "ok"


async def _signin_branch(
    request: Request,
    user_id: str,
    door: AuthDoor,
    memberships: list[Membership],
    is_root: bool,
) -> JSONResponse:
    """Zero fails closed; one mints a session; several yield the chooser.

    Root always mints an operator-scoped session: the console is the landing
    place, and tenants are entered explicitly from there. Users keep the
    zero/one/many branch.
    """
    services = require_bff_services(request)
    if is_root:
        payload = await _session_payload(services, user_id, None, True, "operator")
        response = JSONResponse(status_code=200, content=payload)
        _set_session_cookie(response, request, services, user_id, None, door, True, "operator")
        return response
    live = [row for row in memberships if row.revoked_at is None]
    if not live:
        raise OperatorAccessError(AccessReason.NOT_A_MEMBER)
    tenant_ids = sorted({row.tenant_id for row in live})
    if len(tenant_ids) == 1:
        payload = await _session_payload(services, user_id, tenant_ids[0], is_root)
        response = JSONResponse(status_code=200, content=payload)
        _set_session_cookie(response, request, services, user_id, tenant_ids[0], door, is_root)
        return response
    token = mint_preauth(user_id, door, services.session_secret, services.ticket_ttl_s)
    body = SigninSelection(tenants=await _tenant_choices(services, live))
    response = JSONResponse(status_code=200, content=body.model_dump())
    response.set_cookie(
        PREAUTH_COOKIE,
        token,
        **_cookie_kwargs(request, services.ticket_ttl_s),  # type: ignore[arg-type]
    )
    return response


async def _tenant_choices(services: BffServices, live: list[Membership]) -> list[TenantChoice]:
    """Choice list for the first-login chooser. Skips tenants deleted since grant."""
    choices = []
    for row in sorted(live, key=lambda item: item.tenant_id):
        tenant = await services.tenants.get(row.tenant_id)
        if tenant is None:
            continue
        choices.append(
            TenantChoice(
                tenant_id=row.tenant_id,
                display_name=tenant.display_name,
                role=row.is_admin.value,
                is_default=row.is_default,
            )
        )
    return choices


@router.get("/status", response_model=StatusPayload)
@traced("edge.bff.status")
@timed("edge.bff.status")
async def status(request: Request) -> dict[str, object]:
    """Landing discovery: signup vs signin, SSO button, operator directory."""
    services = require_bff_services(request)
    operators = await services.operators.list()
    resolved = [await _resolve_operator_sso(services, operator) for operator in operators]
    return {
        "operator_exists": len(operators) > 0,
        "sso_enabled": any(item is not None for item in resolved),
        "local_enabled": True,
        "operators": [
            {"id": operator.id, "display_name": operator.display_name} for operator in operators
        ],
    }


@router.post("/signup", status_code=201, response_model=SessionPayload)
@traced("edge.bff.signup")
@timed("edge.bff.signup")
async def signup(request: Request, body: SignupBody) -> JSONResponse:
    """Bootstrap one operator and sign the root straight in. Empty database only."""
    services = require_bff_services(request)
    async with services.limiter:
        if await services.operators.count() > 0:
            return JSONResponse(
                status_code=409,
                content={"error": "already bootstrapped", "kind": "already_bootstrapped"},
            )
        try:
            root_salt, root_hash = hash_password(body.password)
        except ValueError as exc:
            return JSONResponse(
                status_code=400,
                content={"error": f"password: {exc}", "kind": "invalid_request"},
            )
        operator = Operator(
            id=body.operator.id,
            display_name=body.operator.display_name,
            contact=body.operator.contact,
            tenant_prefix=body.operator.tenant_prefix,
        )
        await services.signup.signup(operator, root_salt, root_hash)
        logger.info("estate bootstrapped operator_id=%s", operator.id)
        payload = await _session_payload(services, operator.id, None, True, "operator")
        response = JSONResponse(status_code=201, content=payload)
        _set_session_cookie(
            response, request, services, operator.id, None, "local", True, "operator"
        )
        return response


@router.post("/signup/sso", status_code=201, response_model=SessionPayload)
@traced("edge.bff.signup_sso")
@timed("edge.bff.signup_sso")
async def signup_sso(request: Request, body: SignupSsoBody) -> JSONResponse:
    """SSO bootstrap submit. Operator only; attestation binds the root subject."""
    services = require_bff_services(request)
    async with services.limiter:
        if await services.operators.count() > 0:
            return JSONResponse(
                status_code=409,
                content={"error": "already bootstrapped", "kind": "already_bootstrapped"},
            )
        ticket = validate_signup_claims(
            request.cookies.get(SIGNUP_COOKIE, ""), services.session_secret
        )
        if ticket is None:
            return JSONResponse(
                status_code=401,
                content={"error": "no session", "kind": AccessReason.NO_SESSION.value},
            )
        operator = Operator(
            id=body.operator.id,
            display_name=body.operator.display_name,
            contact=body.operator.contact,
            tenant_prefix=body.operator.tenant_prefix,
            external_subject=ticket.subject,
            external_issuer=ticket.issuer,
        )
        await services.signup.signup(operator, "", "")
        logger.info("estate bootstrapped via sso operator_id=%s", operator.id)
        payload = await _session_payload(services, operator.id, None, True, "operator")
        response = JSONResponse(status_code=201, content=payload)
        _clear_auth_cookies(response)
        _set_session_cookie(response, request, services, operator.id, None, "sso", True, "operator")
        return response


@router.post("/signin", response_model=SessionPayload | SigninSelection)
@traced("edge.bff.signin")
@timed("edge.bff.signin")
async def signin(request: Request, body: SigninBody) -> JSONResponse:
    """Local signin for users and the operator root. Branches on memberships."""
    services = require_bff_services(request)
    async with services.limiter:
        operator = await services.operators.get(body.user_id)
        if operator is not None:
            credential = await services.operators.get_local_credential(operator.id)

            async def record_root(attempts: int, locked_until: datetime | None) -> None:
                await services.operators.update_attempts(operator.id, attempts, locked_until)

            outcome = await _try_local(body.password, credential, record_root)
            if outcome == "invalid":
                return _invalid()
            if outcome == "locked":
                return JSONResponse(status_code=403, content={"error": "locked", "kind": "locked"})
            if outcome == "disabled":
                return JSONResponse(
                    status_code=403,
                    content={"error": "local signin disabled", "kind": "local_disabled"},
                )
            return await _signin_branch(request, operator.id, "local", [], True)
        user = await services.users.get(body.user_id)
        if user is None:
            return _invalid()
        credential = await services.users.get_local_credential(user.user_id)

        async def record_user(attempts: int, locked_until: datetime | None) -> None:
            await services.users.update_attempts(user.user_id, attempts, locked_until)

        outcome = await _try_local(body.password, credential, record_user)
        if outcome == "invalid":
            return _invalid()
        if outcome == "locked":
            return JSONResponse(status_code=403, content={"error": "locked", "kind": "locked"})
        if outcome == "disabled":
            return JSONResponse(
                status_code=403,
                content={"error": "local signin disabled", "kind": "local_disabled"},
            )
        memberships = await services.memberships.list_for_user(user.user_id)
        return await _signin_branch(request, user.user_id, "local", memberships, False)


@router.post("/session/tenant", response_model=SessionPayload)
@traced("edge.bff.session_tenant")
@timed("edge.bff.session_tenant")
async def session_tenant(request: Request, body: SigninTenantBody) -> JSONResponse:
    """Switch tenants on a session, or finish first login on a pre-auth ticket."""
    services = require_bff_services(request)
    preauth = validate_preauth(request.cookies.get(PREAUTH_COOKIE, ""), services.session_secret)
    loaded = await load_session(request)
    session: SessionState | None = loaded if not isinstance(loaded, JSONResponse) else None
    if session is None and preauth is None:
        return JSONResponse(
            status_code=401,
            content={"error": "no session", "kind": AccessReason.NO_SESSION.value},
        )
    if session is not None:
        user_id, door, is_root = session.user_id, session.door, session.is_root
        tenant = await services.tenants.get(body.tenant_id)
        if tenant is None:
            raise OperatorAccessError(AccessReason.TENANT_MISMATCH)
        if session.scope == "operator":
            if not is_root or tenant.operator_id != user_id:
                raise OperatorAccessError(AccessReason.TENANT_MISMATCH)
        elif is_root:
            if tenant.operator_id != user_id:
                raise OperatorAccessError(AccessReason.TENANT_MISMATCH)
        else:
            rows = await services.memberships.list_for_user(user_id)
            if not _live_in(rows, body.tenant_id):
                raise OperatorAccessError(AccessReason.TENANT_MISMATCH)
    else:
        assert preauth is not None
        user_id, door = preauth.user_id, preauth.door
        operator = await services.operators.get(user_id)
        if operator is not None:
            is_root = True
            tenant = await services.tenants.get(body.tenant_id)
            if tenant is None or tenant.operator_id != user_id:
                raise OperatorAccessError(AccessReason.TENANT_MISMATCH)
        else:
            is_root = False
            rows = await services.memberships.list_for_user(user_id)
            if not _live_in(rows, body.tenant_id):
                raise OperatorAccessError(AccessReason.TENANT_MISMATCH)
    payload = await _session_payload(services, user_id, body.tenant_id, is_root)
    response = JSONResponse(status_code=200, content=payload)
    _clear_auth_cookies(response)
    _set_session_cookie(response, request, services, user_id, body.tenant_id, door, is_root)
    logger.info("session issued user_id=%s tenant_id=%s", user_id, body.tenant_id)
    return response


@router.post("/session/operator", response_model=SessionPayload)
@traced("edge.bff.session_operator")
@timed("edge.bff.session_operator")
async def session_operator(request: Request) -> JSONResponse:
    """Restore operator scope. A root steps out of a tenant; no one else enters."""
    session = await load_session(request)
    if isinstance(session, JSONResponse):
        return session
    if not session.is_root:
        raise OperatorAccessError(AccessReason.OPERATOR_MISMATCH)
    services = require_bff_services(request)
    payload = await _session_payload(services, session.user_id, None, True, "operator")
    response = JSONResponse(status_code=200, content=payload)
    _clear_auth_cookies(response)
    _set_session_cookie(
        response, request, services, session.user_id, None, session.door, True, "operator"
    )
    logger.info("operator scope restored user_id=%s", session.user_id)
    return response


@router.get("/session", response_model=SessionPayload)
@traced("edge.bff.session")
@timed("edge.bff.session")
async def get_session(request: Request) -> JSONResponse:
    """Current session. 401 when no valid session exists."""
    session = await load_session(request)
    if isinstance(session, JSONResponse):
        return session
    services = require_bff_services(request)
    payload = await _session_payload(
        services, session.user_id, session.tenant_id, session.is_root, session.scope
    )
    return JSONResponse(status_code=200, content=payload)


@router.get("/session/choices", response_model=SessionChoices)
@traced("edge.bff.session_choices")
@timed("edge.bff.session_choices")
async def session_choices(request: Request) -> JSONResponse:
    """Tenant choices for a valid pre-auth ticket. Powers the SSO chooser page."""
    services = require_bff_services(request)
    preauth = validate_preauth(request.cookies.get(PREAUTH_COOKIE, ""), services.session_secret)
    if preauth is None:
        return JSONResponse(
            status_code=401,
            content={"error": "no session", "kind": AccessReason.NO_SESSION.value},
        )
    rows = await services.memberships.list_for_user(preauth.user_id)
    live = [row for row in rows if row.revoked_at is None]
    choices = await _tenant_choices(services, live)
    return JSONResponse(
        status_code=200,
        content={"tenants": [choice.model_dump() for choice in choices]},
    )


@router.post("/signout")
@traced("edge.bff.signout")
@timed("edge.bff.signout")
async def signout(request: Request) -> JSONResponse:
    """Clear every auth cookie. Idempotent; no session required."""
    _ = request
    response = JSONResponse(status_code=200, content={"ok": True})
    _clear_auth_cookies(response)
    return response


@router.get("/signin/sso")
@traced("edge.bff.sso_start")
@timed("edge.bff.sso_start")
async def sso_start(
    request: Request, operator_id: str = "", mode: str = "signin"
) -> RedirectResponse:
    """Redirect to the operator's provider. Operator rides signed state."""
    services = require_bff_services(request)
    if not operator_id:
        raise HTTPException(status_code=400, detail="operator_id is required")
    if mode not in ("signin", "signup", "link"):
        raise HTTPException(status_code=400, detail="unknown sso mode")
    config = await _operator_sso_config(services, operator_id)
    if config is None:
        raise HTTPException(status_code=400, detail="sso not configured")
    resolved, _ = config
    state, nonce = mint_oauth_state(mode, services.session_secret, operator_id)
    redirect_uri = f"{request.base_url}bff/callback".rstrip("/")
    return RedirectResponse(login_url(resolved, redirect_uri, state, nonce), status_code=302)


async def _operator_sso_config(
    services: BffServices, operator_id: str
) -> tuple[SsoConfig, SecretStr | None] | None:
    """Resolve one operator's SSO config plus client secret. None when unusable."""
    operator = await services.operators.get(operator_id)
    if operator is None:
        return None
    return await _resolve_operator_sso(services, operator)


@router.get("/callback")
@traced("edge.bff.callback")
@timed("edge.bff.callback")
async def callback(request: Request) -> RedirectResponse:
    """Provider return: operator session, session, chooser, link, or signup."""
    services = require_bff_services(request)
    params = request.query_params
    oauth = validate_oauth_state(params.get("state", ""), services.session_secret)
    if oauth is None or not params.get("code"):
        return RedirectResponse("/signin?error=invalid_state", status_code=302)
    operator = await services.operators.get(oauth.operator_id)
    if operator is None:
        return RedirectResponse("/signin?error=unknown_operator", status_code=302)
    resolved = await _resolve_operator_sso(services, operator)
    if resolved is None:
        return RedirectResponse("/signin?error=sso_not_configured", status_code=302)
    config, secret = resolved
    redirect_uri = f"{request.base_url}bff/callback".rstrip("/")
    try:
        async with httpx.AsyncClient() as client:
            tokens = await exchange_code(
                config,
                params["code"],
                redirect_uri,
                client,
                secret,
            )
            keys = await fetch_jwks(config, client, services.jwks)
            claims = validate_id_token(config, str(tokens["id_token"]), keys, nonce=oauth.nonce)
    except SsoError:
        logger.warning("sso callback failed kind=sso", exc_info=True)
        return RedirectResponse("/signin?error=sso_failed", status_code=302)
    if await services.operators.count() == 0:
        ticket = mint_signup_claims(
            claims.issuer,
            claims.subject,
            services.session_secret,
            services.ticket_ttl_s,
            display_name=claims.display_name,
        )
        response = RedirectResponse("/signup?sso=1", status_code=302)
        response.set_cookie(
            SIGNUP_COOKIE,
            ticket,
            **_cookie_kwargs(request, services.ticket_ttl_s),  # type: ignore[arg-type]
        )
        return response
    bound = await services.operators.find_by_external(claims.subject, claims.issuer)
    if bound is not None and bound.id == operator.id:
        response = RedirectResponse("/operator", status_code=302)
        _set_session_cookie(response, request, services, operator.id, None, "sso", True, "operator")
        logger.info("sso root signin operator_id=%s", operator.id)
        return response
    if oauth.mode == "link":
        session = await load_session(request)
        if isinstance(session, JSONResponse):
            return RedirectResponse("/signin?error=no_session", status_code=302)
        if session.scope == "operator":
            if not session.is_root or session.user_id != operator.id:
                return RedirectResponse("/signin?error=operator_mismatch", status_code=302)
            taken = await services.operators.find_by_external(claims.subject, claims.issuer)
            if taken is not None and taken.id != operator.id:
                return RedirectResponse("/signin?error=subject_taken", status_code=302)
            await services.operators.put(
                Operator(
                    id=operator.id,
                    display_name=operator.display_name,
                    contact=operator.contact,
                    tenant_prefix=operator.tenant_prefix,
                    sso_kind=operator.sso_kind,
                    sso_issuer=operator.sso_issuer,
                    sso_client_id=operator.sso_client_id,
                    sso_tenant_hint=operator.sso_tenant_hint,
                    external_subject=claims.subject,
                    external_issuer=claims.issuer,
                )
            )
            logger.info("sso linked operator_id=%s", operator.id)
            return RedirectResponse("/operator", status_code=302)
        existing = await services.users.get_by_external(claims.subject, claims.issuer)
        if existing is not None and existing.user_id != session.user_id:
            return RedirectResponse("/signin?error=subject_taken", status_code=302)
        await services.users.set_external(session.user_id, claims.subject, claims.issuer)
        logger.info("sso linked user_id=%s", session.user_id)
        return RedirectResponse(f"/t/{session.tenant_id}", status_code=302)
    user = await services.users.get_by_external(claims.subject, claims.issuer)
    if user is None:
        user = await services.users.ensure(
            OperatorUser(
                user_id=claims.subject,
                operator_id=operator.id,
                display_name=claims.display_name,
                external_subject=claims.subject,
                external_issuer=claims.issuer,
            )
        )
        logger.info("sso provisioned user_id=%s", user.user_id)
    memberships = await services.memberships.list_for_user(user.user_id)
    live_tenants = sorted({row.tenant_id for row in memberships if row.revoked_at is None})
    if not live_tenants:
        return RedirectResponse("/signin?error=not-a-member", status_code=302)
    if len(live_tenants) == 1:
        tenant_id = live_tenants[0]
        response = RedirectResponse(f"/t/{tenant_id}", status_code=302)
        _set_session_cookie(response, request, services, user.user_id, tenant_id, "sso")
        return response
    token = mint_preauth(user.user_id, "sso", services.session_secret, services.ticket_ttl_s)
    response = RedirectResponse("/tenants?choose=1", status_code=302)
    response.set_cookie(
        PREAUTH_COOKIE,
        token,
        **_cookie_kwargs(request, services.ticket_ttl_s),  # type: ignore[arg-type]
    )
    return response


__all__ = [
    "callback",
    "get_session",
    "router",
    "session_tenant",
    "signin",
    "signout",
    "signup",
    "signup_sso",
    "sso_start",
    "status",
]
