"""Edge settings. Host/port defaults for serving; secrets never live here."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class EdgeConfig(InquestBaseSettings):
    """Frozen settings for the edge server."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_EDGE_", frozen=True, extra="forbid")

    host: str = Field(default="127.0.0.1", description="Bind address for serving.")
    port: int = Field(default=0, ge=0, description="Bind port; 0 picks an ephemeral port.")
    deployment: str = Field(
        default="scratch",
        pattern="^(scratch|production)$",
        description="Deployment boundary controlling test-only routes.",
    )

    @property
    def scratch_routes_enabled(self) -> bool:
        """Whether intentionally unauthenticated scratch routes may be mounted."""
        return self.deployment == "scratch"
