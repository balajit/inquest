"""Deadline fetch. Timeouts become typed failures, never hangs."""

from __future__ import annotations

from typing import Any

import httpx

from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency import FailureKind, ResiliencyError

logger = get_logger(__name__)


async def fetch(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    timeout_s: float,
    **kwargs: Any,
) -> httpx.Response:
    """Send one request with an explicit deadline. Status handling stays with callers."""
    path = url.split("?", 1)[0]
    try:
        return await client.request(method, url, timeout=httpx.Timeout(timeout_s), **kwargs)
    except httpx.TimeoutException as exc:
        logger.warning("http fetch timed out method=%s path=%s", method, path, exc_info=True)
        raise ResiliencyError(FailureKind.TIMEOUT, f"{method} {url}") from exc
    except httpx.ConnectError as exc:
        logger.warning("http fetch refused method=%s path=%s", method, path, exc_info=True)
        raise ResiliencyError(FailureKind.UNAVAILABLE, f"{method} {url}") from exc
