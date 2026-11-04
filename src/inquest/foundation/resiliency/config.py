"""Settings. Budgets and thresholds, never business retry counts."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class ResiliencyConfig(InquestBaseSettings):
    """Policy values for retry, breaker, limiter, and bulkhead."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_RESILIENCY_", frozen=True, extra="forbid")

    max_attempts: int = Field(default=3, ge=1, description="Total tries including the first.")
    base_delay_s: float = Field(default=0.1, ge=0.0, description="First backoff step.")
    max_delay_s: float = Field(default=5.0, ge=0.0, description="Backoff ceiling.")
    jitter_s: float = Field(default=0.1, ge=0.0, description="Uniform jitter added per sleep.")
    retry_after_cap_s: float = Field(
        default=30.0, ge=0.0, description="Cap for honored Retry-After."
    )
    breaker_fail_max: int = Field(default=5, ge=1, description="Failures before the breaker opens.")
    breaker_reset_s: float = Field(default=60.0, ge=0.0, description="Half-open probe delay.")
    limiter_max_rate: float = Field(default=10.0, gt=0.0, description="Acquisitions per period.")
    limiter_period_s: float = Field(default=1.0, gt=0.0, description="Rate period in seconds.")
    bulkhead_limit: int = Field(default=16, ge=1, description="Concurrent entries per bulkhead.")
