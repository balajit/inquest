"""Oracle error classification. Codes only; the shared taxonomy stays in db."""

from __future__ import annotations

AUTH_ORACLE_CODES = frozenset({1017, 1005})
"""Oracle error codes that mean refused credentials."""


def oracle_code(exc: BaseException) -> int | None:
    """Numeric Oracle error code, or None when the failure carries none."""
    code = getattr(exc, "code", None)
    return code if isinstance(code, int) else None


__all__ = ["AUTH_ORACLE_CODES", "oracle_code"]
