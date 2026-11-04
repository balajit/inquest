"""Settings. The vocabulary itself takes no tuning."""

from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class DecorationConfig(InquestBaseSettings):
    """Placeholder preserving the from_env contract. No fields by design."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_DECORATION_", frozen=True, extra="forbid")
