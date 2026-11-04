"""Small message helpers. Free-form key=value, bounded lists, short names."""

from __future__ import annotations

from collections.abc import Sequence


def abbreviate_logger(name: str) -> str:
    """Shorten every segment except the last two to its first letter.

    ``inquest.foundation.resiliency.breaker`` becomes
    ``i.f.resiliency.breaker``. Names with two or fewer segments pass
    through unchanged.
    """
    parts = name.split(".")
    if len(parts) <= 2:
        return name
    head = [part[:1] for part in parts[:-2]]
    return ".".join([*head, *parts[-2:]])


def bounded(values: Sequence[object], limit: int = 5) -> str:
    """Render a short list with an overflow count. Never floods the line."""
    shown = [str(value) for value in values[:limit]]
    rest = len(values) - len(shown)
    base = "[" + ", ".join(shown) + "]"
    if rest <= 0:
        return base
    return f"{base} (+{rest} more)"
