"""Settings. Exporter choice stays with the host, never here."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class TelemetryConfig(InquestBaseSettings):
    """Settings for tracing and metrics. Fail-open: disabling never breaks calls."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_TELEMETRY_", frozen=True, extra="forbid")

    service_name: str = Field(default="inquest", description="Service name for spans.")
    enabled: bool = Field(default=True, description="Create spans when true; NoOp when false.")
