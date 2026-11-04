"""Closed attribute vocabulary. Booleans and enums in, raw hashes out."""

from __future__ import annotations

from enum import Enum, StrEnum
from typing import Any


class SpanOutcome(StrEnum):
    """Terminal span outcomes. Bounded cardinality by construction."""

    SUCCESS = "success"
    ERROR = "error"
    MISS = "miss"


_MAX_STR_LEN = 256


def safe_attributes(candidate: dict[str, Any]) -> dict[str, bool | str | int | float]:
    """Coerce a candidate mapping to the closed vocabulary.

    Keeps bools, ints, floats, short strings, and enums (as their value
    when scalar, else their name). Drops None, collections, and objects.
    Strings truncate at 256 chars; overlong raw digests degrade to a
    boolean presence flag handled by the caller, never stored raw.
    """
    clean: dict[str, bool | str | int | float] = {}
    for key, value in candidate.items():
        if isinstance(value, bool):
            clean[key] = value
        elif isinstance(value, Enum):
            inner = value.value
            clean[key] = inner if isinstance(inner, (bool, str, int, float)) else value.name
        elif isinstance(value, int | float):
            clean[key] = value
        elif isinstance(value, str):
            clean[key] = value[:_MAX_STR_LEN]
    return clean
