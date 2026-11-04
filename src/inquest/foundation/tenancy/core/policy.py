"""Role checks now; attribute skeleton for later edge use."""

from __future__ import annotations

from collections.abc import Mapping

from inquest.foundation.tenancy.core.errors import PolicyDenied


def has_role(granted: frozenset[str], required: str) -> bool:
    """True when the required role is granted. Pure membership."""
    return required in granted


def require_roles(granted: frozenset[str], *required: str) -> frozenset[str]:
    """Assert every required role. Raises naming the first missing one."""
    for role in required:
        if role not in granted:
            raise PolicyDenied(requirement=f"role:{role}")
    return granted


def check_attributes(granted: Mapping[str, str], rules: Mapping[str, str]) -> bool:
    """True when every rule equals the granted attribute. Exact match only."""
    return all(granted.get(key) == value for key, value in rules.items())
