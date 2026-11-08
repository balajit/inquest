"""Typed error mapping. Every failure crosses the wire with kind, never payload."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency import AuthFailedError, FailureKind, ResiliencyError
from inquest.operator.model import OperatorAccessError
from inquest.registry.persistence.repositories import RegistryRowError
from inquest.runtime.db import DatasourceError, DatasourceRefusedError
from inquest.runtime.logs import LogSearchError

logger = get_logger(__name__)

_STATUS_BY_KIND = {
    FailureKind.TIMEOUT: 504,
    FailureKind.RATE_LIMITED: 429,
    FailureKind.UNAVAILABLE: 502,
    FailureKind.AUTH_FAILED: 502,
    FailureKind.NOT_CONFIGURED: 500,
}


def _error(status: int, kind: str, message: str, **extra: object) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message, "kind": kind, **extra})


async def _validation_handler(request: Request, exc: Exception) -> JSONResponse:
    _ = request
    assert isinstance(exc, RequestValidationError)
    first = exc.errors()[0] if exc.errors() else {}
    loc = ".".join(str(part) for part in first.get("loc", ())) or "body"
    detail = f"{loc}: {first.get('msg', 'invalid')}"
    return _error(400, "invalid_request", detail, exc_type=type(exc).__name__)


async def _refused_handler(request: Request, exc: Exception) -> JSONResponse:
    _ = request
    assert isinstance(exc, DatasourceRefusedError)
    logger.warning("catalog capture refused table=%s reason=%s", exc.table, exc.reason)
    return _error(
        403, "refused", str(exc), table=exc.table, reason=exc.reason, forms=list(exc.forms)
    )


async def _auth_failed_handler(request: Request, exc: Exception) -> JSONResponse:
    _ = request
    assert isinstance(exc, AuthFailedError)
    return _error(502, FailureKind.AUTH_FAILED.value, "provider credentials rejected")


async def _operator_access_handler(request: Request, exc: Exception) -> JSONResponse:
    _ = request
    assert isinstance(exc, OperatorAccessError)
    logger.warning("operator access refused reason=%s", exc.reason.value)
    return _error(403, exc.reason.value, str(exc))


async def _resiliency_handler(request: Request, exc: Exception) -> JSONResponse:
    _ = request
    assert isinstance(exc, ResiliencyError)
    status = _STATUS_BY_KIND.get(exc.kind, 500)
    logger.warning("provider call failed kind=%s", exc.kind.value)
    return _error(status, exc.kind.value, "provider call failed")


async def _bad_shape_handler(request: Request, exc: Exception) -> JSONResponse:
    _ = request
    assert isinstance(exc, (LogSearchError, DatasourceError))
    return _error(400, "invalid_request", str(exc), exc_type=type(exc).__name__)


async def _registry_row_handler(request: Request, exc: Exception) -> JSONResponse:
    _ = request
    assert isinstance(exc, RegistryRowError)
    logger.warning("registry row violates the capture contract detail=%s", str(exc)[:200])
    return _error(422, "registry_row_invalid", str(exc))


async def _http_handler(request: Request, exc: Exception) -> JSONResponse:
    _ = request
    assert isinstance(exc, HTTPException)
    return _error(exc.status_code, "http_error", str(exc.detail))


async def _unexpected_handler(request: Request, exc: Exception) -> JSONResponse:
    _ = request
    logger.exception("request failed kind=unexpected")
    return _error(500, "unexpected", "unexpected failure", exc_type=type(exc).__name__)


def register_exception_handlers(app: FastAPI) -> None:
    """Attach the typed mapping. Most specific first; unexpected last."""
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_exception_handler(DatasourceRefusedError, _refused_handler)
    app.add_exception_handler(OperatorAccessError, _operator_access_handler)
    app.add_exception_handler(AuthFailedError, _auth_failed_handler)
    app.add_exception_handler(LogSearchError, _bad_shape_handler)
    app.add_exception_handler(DatasourceError, _bad_shape_handler)
    app.add_exception_handler(RegistryRowError, _registry_row_handler)
    app.add_exception_handler(ResiliencyError, _resiliency_handler)
    app.add_exception_handler(HTTPException, _http_handler)
    app.add_exception_handler(Exception, _unexpected_handler)
