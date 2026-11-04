"""Additive fail-open metrics. A telemetry failure never fails the call."""

from __future__ import annotations

from typing import Any


def emit_counter(name: str, value: float = 1.0, attributes: dict[str, Any] | None = None) -> None:
    """Record a counter increment. Never raises; drops on any backend error."""
    try:
        from opentelemetry import metrics

        meter = metrics.get_meter("inquest")
        counter = meter.create_counter(name)
        counter.add(value, dict(attributes or {}))
    except Exception:
        return
