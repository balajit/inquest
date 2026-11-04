"""Settings. DSNs are secrets; sizes are plain values."""

from enum import StrEnum

from pydantic import Field, SecretStr
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class DatabaseName(StrEnum):
    """The two databases. No cross-DB joins, one chain each."""

    METADATA = "metadata"
    INVESTIGATIONS = "investigations"


class PersistenceConfig(InquestBaseSettings):
    """Engine sizing and DSNs. Created once at boot, injected everywhere else."""

    model_config = SettingsConfigDict(
        env_prefix="INQUEST_PERSISTENCE_", frozen=True, extra="forbid"
    )

    metadata_dsn: SecretStr = Field(description="Metadata DB DSN, e.g. postgresql+asyncpg://…")
    investigations_dsn: SecretStr = Field(
        description="Investigations DB DSN, e.g. postgresql+asyncpg://…"
    )
    pool_size: int = Field(default=5, ge=1, description="Persistent pool connections per engine.")
    pool_max_overflow: int = Field(default=5, ge=0, description="Burst connections per engine.")
