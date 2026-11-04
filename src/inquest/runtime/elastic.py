"""Elastic log search adapter. SDK at the edge; core stays pure."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import cast

from elasticsearch import AsyncElasticsearch
from elasticsearch.exceptions import (
    AuthenticationException,
    AuthorizationException,
    NotFoundError,
)

from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.resiliency import (
    AuthFailedError,
    FailureKind,
    ResiliencyError,
)
from inquest.foundation.telemetry import timed, traced
from inquest.runtime.config import RuntimeConfig
from inquest.runtime.logs import (
    LogSearchError,
    LogSearchRequest,
    LogSearchResult,
    build_search_body,
    parse_search_payload,
    resolve_window,
)

SearchCaller = Callable[[list[str], dict[str, object]], Awaitable[Mapping[str, object]]]

logger = get_logger(__name__)


def _retry_after_hint(exc: BaseException) -> float | None:
    meta = getattr(exc, "meta", None)
    headers = getattr(meta, "headers", None)
    if not isinstance(headers, Mapping):
        return None
    for key in ("Retry-After", "retry-after", "Retry_After"):
        raw = headers.get(key)
        if isinstance(raw, bool):
            continue
        if isinstance(raw, int | float):
            return max(0.0, float(raw))
        if isinstance(raw, str):
            try:
                return max(0.0, float(raw.strip()))
            except ValueError:
                continue
    return None


def is_missing_index(exc: BaseException) -> bool:
    """True when the cluster reports no such index. Caller returns empty."""
    if isinstance(exc, NotFoundError):
        return True
    return getattr(exc, "status_code", None) == 404


def map_search_error(exc: BaseException) -> BaseException:
    """Map provider failures onto the typed taxonomy. Missing is not an error."""
    if isinstance(exc, ResiliencyError | LogSearchError):
        return exc
    if isinstance(exc, AuthenticationException | AuthorizationException):
        return AuthFailedError("elastic search refused")
    status = getattr(exc, "status_code", None)
    status_code = status if isinstance(status, int) else None
    if status_code in (401, 403):
        return AuthFailedError("elastic search refused")
    if status_code == 429:
        failure = ResiliencyError(FailureKind.RATE_LIMITED, "elastic search throttled")
        hint = _retry_after_hint(exc)
        if hint is not None:
            return failure.with_retry_after(hint)
        return failure
    if isinstance(exc, TimeoutError | asyncio.TimeoutError):
        return ResiliencyError(FailureKind.TIMEOUT, "elastic search timed out")
    name = type(exc).__name__
    if name in ("ConnectionError", "ConnectionTimeout", "TransportError", "SSLError"):
        return ResiliencyError(FailureKind.UNAVAILABLE, "elastic search unavailable")
    if isinstance(exc, ConnectionError):
        return ResiliencyError(FailureKind.UNAVAILABLE, "elastic search unavailable")
    if status_code is not None and 400 <= status_code < 500:
        return LogSearchError(f"elastic search rejected: {status_code}")
    if status_code is not None:
        return ResiliencyError(FailureKind.UNAVAILABLE, "elastic search unavailable")
    if name.endswith("Error") and "elasticsearch" in type(exc).__module__:
        return ResiliencyError(FailureKind.UNAVAILABLE, "elastic search unavailable")
    return ResiliencyError(FailureKind.UNAVAILABLE, "elastic search unavailable")


def build_caller(client: AsyncElasticsearch, timeout_s: float) -> SearchCaller:
    """Bind one client to the caller seam. SDK details stay here."""

    @traced("runtime.logs.fetch")
    @timed("runtime.logs.fetch")
    async def _call(indices: list[str], body: dict[str, object]) -> Mapping[str, object]:
        # ES time units reject fractional seconds ("5.0s"); :g renders whole values cleanly.
        timeout = f"{timeout_s:g}s"
        logger.debug(
            "search fetch sending indices=%s timeout=%s",
            bounded(indices),
            timeout,
        )
        response = await client.search(
            index=indices,
            body=body,
            timeout=timeout,
            allow_partial_search_results=False,
            ignore_unavailable=True,
        )
        raw: object = response.body
        if not isinstance(raw, Mapping):
            raise ResiliencyError(FailureKind.UNAVAILABLE, "empty search response")
        return cast("Mapping[str, object]", raw)

    return _call


class ElasticLogSearchService:
    """Log search port over a search cluster. Single attempt; gateway retries."""

    def __init__(self, config: RuntimeConfig | None, caller: SearchCaller) -> None:
        self._config = config or RuntimeConfig()
        self._caller = caller

    @traced("runtime.logs.search")
    @timed("runtime.logs.search")
    async def search(self, request: LogSearchRequest) -> LogSearchResult:
        """Run one scoped search. Missing indices yield empty hits."""
        logger.debug(
            "log search requested tenant_id=%s index=%s has_query=%s limit=%d offset=%d",
            request.tenant_id,
            request.index,
            bool(request.query.strip()),
            request.limit,
            request.offset,
        )
        indices, body = build_search_body(request, self._config)
        _, _, truncated = resolve_window(
            request.limit, request.offset, self._config.max_limit, self._config.max_window
        )
        try:
            payload = await self._caller(indices, body)
        except Exception as exc:
            if is_missing_index(exc):
                logger.warning(
                    "log search missing index tenant_id=%s index=%s",
                    request.tenant_id,
                    request.index,
                    exc_info=True,
                )
                return LogSearchResult(
                    hits=[],
                    total=0,
                    truncated=truncated,
                    limitation_code="truncated" if truncated else "",
                )
            mapped = map_search_error(exc)
            logger.exception(
                "log search failed tenant_id=%s index=%s kind=%s",
                request.tenant_id,
                request.index,
                mapped.kind.value if isinstance(mapped, ResiliencyError) else type(mapped).__name__,
            )
            raise mapped from exc
        try:
            result = parse_search_payload(payload, request.tenant_id, truncated)
        except LogSearchError:
            logger.exception(
                "log search response malformed tenant_id=%s index=%s",
                request.tenant_id,
                request.index,
            )
            raise
        if truncated:
            logger.warning(
                "log search truncated tenant_id=%s index=%s limit=%d offset=%d",
                request.tenant_id,
                request.index,
                request.limit,
                request.offset,
            )
        logger.info(
            "log search completed tenant_id=%s index=%s total=%d truncated=%s",
            request.tenant_id,
            request.index,
            result.total,
            result.truncated,
        )
        return result


__all__ = [
    "ElasticLogSearchService",
    "SearchCaller",
    "build_caller",
    "is_missing_index",
    "map_search_error",
]
