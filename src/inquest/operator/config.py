"""Operator settings. Ceilings and defaults only; no credentials, no behavior switches."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class OperatorConfig(InquestBaseSettings):
    """Frozen operator settings. One env var per leaf; secrets never live here."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_OPERATOR_", frozen=True, extra="forbid")

    review_cadence_days: int = Field(
        default=90, ge=1, description="Days between profile re-reviews."
    )
    github_api_url: str = Field(
        default="https://api.github.com", description="GitHub API base URL."
    )
    github_timeout_s: float = Field(
        default=30.0, gt=0.0, description="Per-call deadline for GitHub reads."
    )
    pending_timeout_s: float = Field(
        default=300.0, gt=0.0, description="Janitor threshold for stuck pending records."
    )
    fact_auto_admit: float = Field(
        default=0.9, ge=0.0, le=1.0, description="Auto-admit band for learned facts."
    )


__all__ = ["OperatorConfig"]
