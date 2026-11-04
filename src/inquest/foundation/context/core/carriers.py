"""Immutable context carriers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ContextCarriers:
    """Snapshot of propagated scope. Immutable, no globals mutated on read."""

    tenant_id: str | None = None
    investigation_id: str | None = None
    correlation_id: str | None = None
