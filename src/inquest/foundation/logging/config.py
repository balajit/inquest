"""Settings: level and format switches only."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class LoggingConfig(InquestBaseSettings):
    """Settings for the JSON line logger. Debug off by default in prod."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_LOGGING_", frozen=True, extra="forbid")

    level: str = Field(default="INFO", description="Root level name for Inquest loggers.")
    json_enabled: bool = Field(default=True, description="Emit single-line JSON records.")
    file_enabled: bool = Field(default=True, description="Mirror records to a log file.")
    file_dir: str = Field(default="logs", description="Directory for the log file.")
    file_name: str = Field(default="inquest.log", description="Log file name.")
    file_max_bytes: int = Field(default=10485760, ge=1, description="Rotate after this many bytes.")
    file_backup_count: int = Field(
        default=5, ge=0, description="Rotated files kept beside the live one."
    )
