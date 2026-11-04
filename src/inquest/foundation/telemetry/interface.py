"""Defines the tracing pattern. It exposes no runtime port.

Consumers apply ``@traced`` directly. The host owns the TracerProvider
and exporter; this package depends on ``opentelemetry-api`` only and
never configures an SDK.
"""

__all__: list[str] = []
