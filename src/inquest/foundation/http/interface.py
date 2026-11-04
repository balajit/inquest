"""Defines the HTTP pattern. It exposes no runtime port.

Clients live in the ClientPool; every call carries an explicit deadline.
Blocking SDKs cross the shared bridge instead of spawning threads per call.
"""

__all__: list[str] = []
