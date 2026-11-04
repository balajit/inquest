"""Tenant-scoped key builder. Keys embed tenant by construction."""

from inquest.foundation.caching.core.keys import cache_key

__all__ = ["cache_key"]
