"""Settings. No tunables yet; preserves the from_env contract."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class ContextConfig(InquestBaseSettings):
    """Settings for context propagation."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_CONTEXT_", frozen=True, extra="forbid")

    strict_tenant: bool = Field(
        default=True, description="Reject missing tenant when enforced downstream."
    )
