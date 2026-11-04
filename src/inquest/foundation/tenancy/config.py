"""Settings. Tenancy strictness plus quota defaults."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class TenancyConfig(InquestBaseSettings):
    """Tenant enforcement switches."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_TENANCY_", frozen=True, extra="forbid")

    strict_tenant: bool = Field(default=True, description="Reject missing tenants before any I/O.")


class QuotaConfig(InquestBaseSettings):
    """Quota defaults. Per-call overrides name their own scope and limit."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_QUOTA_", frozen=True, extra="forbid")

    default_limit: int = Field(default=100, ge=1, description="Consumptions per window.")
    default_window_s: float = Field(default=60.0, gt=0.0, description="Window in seconds.")
