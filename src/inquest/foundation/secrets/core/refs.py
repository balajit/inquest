"""Connection reference. Names the secret, never carries it."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class SecretRef(BaseModel):
    """What to fetch: a key plus an optional file name. Frozen."""

    model_config = ConfigDict(frozen=True)

    key: str = Field(description="Secret key, e.g. the env var or file name.")
    version: str | None = Field(
        default=None, description="Store version, when the store supports it."
    )
    tenant_id: str = Field(
        default="", description="Owning tenant for tenant-scoped stores; empty means unscoped."
    )
