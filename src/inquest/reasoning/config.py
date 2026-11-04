"""Reasoning settings. Ceilings only; no provider credentials live here."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class ReasoningConfig(InquestBaseSettings):
    """Frozen settings for the reasoning core."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_REASONING_", frozen=True, extra="forbid")

    max_turns: int = Field(default=8, ge=1, description="Turn ceiling per run.")
    turn_timeout_s: float = Field(default=60.0, gt=0.0, description="Deadline for one turn.")
    token_ceiling: int = Field(
        default=100000, ge=1, description="Run token ceiling; halts when reached."
    )
