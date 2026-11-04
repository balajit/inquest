"""Caching: port-guarded dumb bytes. Real backends implement the port."""

from inquest.foundation.caching.config import CacheConfig
from inquest.foundation.caching.core.keys import cache_key
from inquest.foundation.caching.interface import CachePort

__all__ = ["CacheConfig", "CachePort", "cache_key"]
