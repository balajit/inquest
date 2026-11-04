"""Defines the logging pattern. It exposes no runtime port.

Consumers call ``get_logger(__name__)`` directly and ``configure_logging``
once at boot. There is no seam to fake, so no protocol lives here.
"""

__all__: list[str] = []
