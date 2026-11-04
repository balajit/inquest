"""Settings: level and format switches only."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class LoggingConfig(InquestBaseSettings):
    """Settings for the JSON line logger. Debug off by default in prod."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_LOGGING_", frozen=True, extra="forbid")

    level: str = Field(default="INFO", description="Root level name for Inquest loggers.")
    json_enabled: bool = Field(default=True, description="Emit single-line JSON records.")
