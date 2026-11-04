"""Settings. Timeouts and connection ceilings, never provider logic."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class HttpConfig(InquestBaseSettings):
    """Client pool sizing and call deadlines."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_HTTP_", frozen=True, extra="forbid")

    default_timeout_s: float = Field(default=10.0, gt=0.0, description="Per-call deadline.")
    max_connections: int = Field(default=32, ge=1, description="Pooled connections per client.")
    max_keepalive: int = Field(default=8, ge=1, description="Kept-alive connections per client.")
