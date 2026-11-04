"""Boundary guards. Tenant first, quota second, both before any I/O."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Awaitable, Callable

from inquest.foundation.logging import get_logger
from inquest.foundation.tenancy.core.errors import (
    QuotaExhausted,
    TenantMismatch,
    TenantMissing,
)
from inquest.foundation.tenancy.core.scope import require_tenant
from inquest.foundation.tenancy.interface import QuotaEnforcerPort

logger = get_logger(__name__)


def _explicit_tenant(
    func: Callable[..., object], args: tuple[object, ...], kwargs: dict[str, object]
) -> str | None:
    """Find an explicitly passed tenant_id in kwargs or bound positionals."""
    candidate = kwargs.get("tenant_id")
    if isinstance(candidate, str):
        return candidate
    try:
        bound = inspect.signature(func).bind_partial(*args, **kwargs)
    except (TypeError, ValueError):
        return None
    candidate = bound.arguments.get("tenant_id")
    return candidate if isinstance(candidate, str) else None


def _maybe_inject(
    func: Callable[..., object], args: tuple[object, ...], kwargs: dict[str, object], resolved: str
) -> tuple[tuple[object, ...], dict[str, object]]:
    """Add tenant_id when the function declares it and no value arrived.

    An explicit or defaulted None counts as missing: the guard already
    resolved a tenant, so the function receives it instead of None.
    """
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return args, kwargs
    if "tenant_id" not in params:
        return args, kwargs
    if kwargs.get("tenant_id") is not None:
        return args, kwargs
    try:
        bound = inspect.signature(func).bind_partial(*args, **kwargs)
    except (TypeError, ValueError):
        return args, kwargs
    if bound.arguments.get("tenant_id") is not None:
        return args, kwargs
    names = list(params)
    index = names.index("tenant_id")
    kind = params["tenant_id"].kind
    if len(args) > index and kind in (
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    ):
        renewed = list(args)
        renewed[index] = resolved
        return tuple(renewed), kwargs
    if kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY):
        return args, {**kwargs, "tenant_id": resolved}
    return args, kwargs


def tenant_scoped[**P, T](func: Callable[P, T]) -> Callable[P, T]:
    """Reject missing or mismatched tenants; inject when missing or None."""

    if inspect.iscoroutinefunction(func):

        @functools.wraps(func)
        async def _async_wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            try:
                resolved = require_tenant(_explicit_tenant(func, args, dict(kwargs)))
            except (TenantMissing, TenantMismatch) as exc:
                logger.warning("tenant scope rejected reason=%s", type(exc).__name__, exc_info=True)
                raise
            call_args, call_kwargs = _maybe_inject(func, args, dict(kwargs), resolved)
            result: T = await func(*call_args, **call_kwargs)  # type: ignore[arg-type]
            return result

        return _async_wrapper  # type: ignore[return-value]

    @functools.wraps(func)
    def _sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            resolved = require_tenant(_explicit_tenant(func, args, dict(kwargs)))
        except (TenantMissing, TenantMismatch) as exc:
            logger.warning("tenant scope rejected reason=%s", type(exc).__name__, exc_info=True)
            raise
        call_args, call_kwargs = _maybe_inject(func, args, dict(kwargs), resolved)
        result: T = func(*call_args, **call_kwargs)  # type: ignore[arg-type]
        return result

    return _sync_wrapper


def quota_guarded[**P, T](
    enforcer: QuotaEnforcerPort,
    scope: str,
    limit: int,
    window_s: float,
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Awaitable[T]]]:
    """Consume quota before each async call. Exhaustion fails closed."""

    def _decorator(func: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        @functools.wraps(func)
        async def _wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            try:
                tenant = require_tenant(_explicit_tenant(func, args, dict(kwargs)))
            except (TenantMissing, TenantMismatch) as exc:
                logger.warning("tenant scope rejected reason=%s", type(exc).__name__, exc_info=True)
                raise
            decision = await enforcer.check_and_consume(tenant, scope, limit, window_s)
            if not decision.allowed:
                logger.warning(
                    "quota exhausted tenant_id=%s scope=%s limit=%d",
                    tenant,
                    scope,
                    limit,
                )
                raise QuotaExhausted(tenant, scope, limit)
            call_args, call_kwargs = _maybe_inject(func, args, dict(kwargs), tenant)
            result: T = await func(*call_args, **call_kwargs)  # type: ignore[arg-type]
            return result

        return _wrapper

    return _decorator
