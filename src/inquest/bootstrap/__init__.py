"""Thin process assembly over the foundation libraries. Owns providers and pools, never logic."""

from inquest.bootstrap.assembly import Assembled, assemble, teardown

__all__ = ["Assembled", "assemble", "teardown"]
