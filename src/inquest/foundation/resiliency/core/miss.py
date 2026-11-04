"""Absence values. Empty is not broken; miss reasons say which."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class MissReason(StrEnum):
    """Why nothing came back, without calling it a failure."""

    EMPTY = "empty"
    TRUNCATED = "truncated"
    FILTERED = "filtered"
    DENIED = "denied"


@dataclass(frozen=True, slots=True)
class Miss:
    """A typed absence. Callers return this instead of raising."""

    reason: MissReason
    detail: str = ""


def is_miss(value: Any) -> bool:
    """True when the value is a typed absence rather than data or an error."""
    return isinstance(value, Miss)
