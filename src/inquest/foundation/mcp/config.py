"""Settings. Client timeouts only; server inventory lives with its owners."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class McpConfig(InquestBaseSettings):
    """Client timeouts for MCP transports. Secrets ride server entries, never here."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_MCP_", frozen=True, extra="forbid")

    default_timeout_s: float = Field(
        default=60.0, gt=0.0, description="HTTP client deadline; callers honor when set."
    )
