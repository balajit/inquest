"""Scrub secret values from escaping errors. Top-level SecretStr args only."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Iterable

from pydantic import SecretStr

from inquest.foundation.logging import get_logger

_MASK = "***"

logger = get_logger(__name__)


def _collect_secret_values(args: tuple[object, ...], kwargs: dict[str, object]) -> list[str]:
    values: list[str] = []
    for value in (*args, *kwargs.values()):
        if isinstance(value, SecretStr):
            peeked = value.get_secret_value()
            if peeked:
                values.append(peeked)
    return values


def redact_text(message: str, secrets: Iterable[str]) -> str:
    """Replace every secret substring with the mask. Order-independent."""
    scrubbed = message
    for secret in secrets:
        if secret:
            scrubbed = scrubbed.replace(secret, _MASK)
    return scrubbed


def redacted[**P, T](func: Callable[P, T]) -> Callable[P, T]:
    """Re-raise escaping errors with secret values scrubbed. Sync and async."""

    def _scrub(
        exc: BaseException, secrets: list[str], memo: dict[int, BaseException]
    ) -> BaseException:
        if id(exc) in memo:
            return memo[id(exc)]
        if not secrets:
            return exc
        cleaned = redact_text(str(exc), secrets)
        try:
            rebuilt: BaseException = type(exc)(cleaned)
        except Exception:
            rebuilt = RuntimeError(cleaned)
        memo[id(exc)] = rebuilt
        cause = exc.__cause__
        rebuilt.__cause__ = _scrub(cause, secrets, memo) if cause is not None else None
        # Severed, never the original: the scrubbed cause above carries the chain.
        rebuilt.__context__ = None
        rebuilt.__suppress_context__ = True
        rebuilt.__traceback__ = exc.__traceback__
        return rebuilt

    def _secrets(args: tuple[object, ...], kwargs: dict[str, object]) -> list[str]:
        return _collect_secret_values(args, kwargs)

    if inspect.iscoroutinefunction(func):

        @functools.wraps(func)
        async def _async_wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            secrets = _secrets(args, dict(kwargs))
            try:
                result: T = await func(*args, **kwargs)
            except Exception as exc:
                scrubbed = _scrub(exc, secrets, {})
                if secrets:
                    logger.error(
                        "exception redacted exc_type=%s secrets=%d",
                        type(exc).__name__,
                        len(secrets),
                        exc_info=True,
                    )
            else:
                return result
            # Raised outside the handler so the original never attaches
            # as __context__; its scrubbed copy rides on __cause__ instead.
            raise scrubbed

        return _async_wrapper  # type: ignore[return-value]

    @functools.wraps(func)
    def _sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        secrets = _secrets(args, dict(kwargs))
        try:
            result: T = func(*args, **kwargs)
        except Exception as exc:
            scrubbed = _scrub(exc, secrets, {})
            if secrets:
                logger.error(
                    "exception redacted exc_type=%s secrets=%d",
                    type(exc).__name__,
                    len(secrets),
                    exc_info=True,
                )
        else:
            return result
        raise scrubbed

    return _sync_wrapper
