"""Evidence settings. Ceilings only; no provider credentials live here."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class EvidenceGatewayConfig(InquestBaseSettings):
    """Frozen settings for the evidence gateway."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_EVIDENCE_", frozen=True, extra="forbid")

    default_limit: int = Field(default=50, ge=1, description="Default page size per retrieve.")
    max_limit: int = Field(default=200, ge=1, description="Ceiling for one retrieve page.")
    provider_timeout_s: float = Field(
        default=5.0, gt=0.0, description="Per-family deadline for fanned-out collection."
    )
