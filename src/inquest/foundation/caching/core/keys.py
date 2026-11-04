"""Key format is always tenant:boundary:fingerprint. No content-only keys."""

from __future__ import annotations


def cache_key(tenant_id: str, boundary: str, fingerprint: str) -> str:
    """Build a tenant-scoped key. Empty segments are rejected, never coerced."""
    for label, segment in (
        ("tenant_id", tenant_id),
        ("boundary", boundary),
        ("fingerprint", fingerprint),
    ):
        if not segment or ":" in segment:
            raise ValueError(f"invalid cache key segment: {label}")
    return f"{tenant_id}:{boundary}:{fingerprint}"
