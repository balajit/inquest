"""Operator settings. Ceilings and defaults only; no credentials, no behavior switches."""

from __future__ import annotations

from pydantic import Field, SecretStr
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
    session_secret: SecretStr | None = Field(
        default=None,
        description="HMAC key for session/pre-auth tickets. Required; serve fails fast when unset.",
    )
    session_ttl_s: int = Field(
        default=28800, ge=60, description="Session cookie lifetime in seconds."
    )
    ticket_ttl_s: int = Field(
        default=300, ge=60, description="Pre-auth and signup-claim ticket lifetime in seconds."
    )
    signin_rate_per_minute: int = Field(
        default=30, ge=1, description="Signin/signup attempts allowed per minute."
    )
    stats_tick_s: float = Field(
        default=3600.0, gt=0.0, description="Seconds between stats-poller ticks."
    )
    stats_retention_days: int = Field(
        default=90, ge=1, description="Raw sample retention for the stats janitor."
    )


__all__ = ["OperatorConfig"]
