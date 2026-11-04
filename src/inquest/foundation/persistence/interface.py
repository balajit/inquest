"""Defines the persistence pattern. It exposes no runtime port.

Engines live in the EnginePool; repositories take sessions, never engines.
Alembic chains consume the two Base metadata objects directly.
"""

__all__: list[str] = []
