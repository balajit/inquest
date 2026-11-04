"""Defines the settings pattern. It exposes no runtime port.

Consumers depend on this package directly, not through a protocol:
import the frozen ``*Config`` subclass and call ``from_env()`` once at
process boot. There is no seam to fake, so no protocol lives here.
"""

__all__: list[str] = []
