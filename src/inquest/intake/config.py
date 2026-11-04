"""Intake settings. Ceilings only; no provider credentials live here."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class IntakeConfig(InquestBaseSettings):
    """Frozen settings for intake and triage."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_INTAKE_", frozen=True, extra="forbid")

    max_problem_chars: int = Field(
        default=4000, ge=1, description="Problem text ceiling; longer refuses."
    )
    max_vocabulary_terms: int = Field(
        default=2000, ge=1, description="Frozen-term ceiling; more refuses."
    )
    max_batch_items: int = Field(default=50, ge=1, description="Batch item ceiling; more refuses.")
