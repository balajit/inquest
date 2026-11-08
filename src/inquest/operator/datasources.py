"""Tenant datasource catalog. Shared definitions, like tokens.

One row names a reachable store: dialect, credential reference, approved
scope, verified flag. Profiles bind by datasource_id; repos claim schemas
per datasource. Secrets stay in the credential store, never here.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class TenantDatasource(BaseModel):
    """One shared datasource definition. Names only, never secrets."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    datasource_id: str = Field(min_length=1, description="Shared name repos claim.")
    dialect: Literal["postgresql", "oracle"] = Field(
        default="postgresql", description="Catalog adapter that reflects this source."
    )
    credential: str = Field(default="", description="Credential-store name, not the secret.")
    schemas: tuple[str, ...] = Field(default=(), description="Approved schemas.")
    tables: tuple[str, ...] = Field(default=(), description="Approved tables.")
    verified: bool = Field(default=False, description="True after a passing probe.")
    stats_polling_disabled: bool = Field(
        default=False, description="True opts out of the hourly stats poller."
    )


__all__ = ["TenantDatasource"]
