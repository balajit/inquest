"""Settings. Names the resolution order, never the values."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class SecretsConfig(InquestBaseSettings):
    """Which stores resolve, in order. Unknown names fail closed at boot."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_SECRETS_", frozen=True, extra="forbid")

    chain: tuple[str, ...] = Field(
        default=("env", "file"), description="Store names tried in order."
    )
    file_dir: str | None = Field(
        default=None, description="Directory holding 0600 secret files, if the file store is used."
    )
