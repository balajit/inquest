"""Route request bodies. Port envelopes are reused directly where they fit.

Code search and catalog capture need HTTP-specific shapes (no corpus is
shipped per request; the server reads its configured checkout, and the DSN
arrives as a plain string the server wraps in SecretStr). Log search and
evidence retrieval reuse their port envelopes verbatim.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from inquest.runtime.db import DatabaseDialect


class CodeSearchBody(BaseModel):
    """Code search over the server's configured checkout."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    query: str = Field(description="Natural-language or identifier query.")
    limit: int = Field(default=20, ge=1)
    repo_ref: str = Field(default="checkout", min_length=1)
    revision: str = Field(default="worktree", min_length=1)


class DatasourceBody(BaseModel):
    """Connection info for one catalog capture. Secret material stays a string."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1)
    dialect: DatabaseDialect
    namespace: str | None = Field(default=None)
    dsn: SecretStr


class CatalogCaptureBody(BaseModel):
    """Capture or refresh one datasource catalog."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    source: DatasourceBody
    table_allowlist: tuple[str, ...] | None = None
    max_tables: int = Field(default=500, ge=1)
    max_age_s: float | None = None
    force_refresh: bool = False
