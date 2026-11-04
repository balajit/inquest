"""Settings. TTL defaults only; invalidation triggers live per boundary."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class CacheConfig(InquestBaseSettings):
    """Cache TTL defaults. Each boundary still names its own trigger."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_CACHE_", frozen=True, extra="forbid")

    default_ttl_s: float = Field(default=300.0, gt=0.0, description="Fallback TTL in seconds.")
    negative_ttl_s: float = Field(default=30.0, gt=0.0, description="Absence-proof TTL in seconds.")
