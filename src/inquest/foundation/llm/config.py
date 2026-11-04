"""Settings. Provider selection and deadlines, never provider logic."""

from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class LlmConfig(InquestBaseSettings):
    """Client settings for LLM completion. Secrets stay in SecretStr."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_LLM_", frozen=True, extra="forbid")

    provider: Literal["openai", "anthropic", "google", "muse"] = Field(
        default="openai", description="Driver to build; operator-selected."
    )
    model: str = Field(
        default="", description="Model id; empty fails closed at build or call time."
    )
    api_key: SecretStr = Field(
        default=SecretStr(""), description="Provider key; empty fails closed at build."
    )
    base_url: str = Field(
        default="", description="Endpoint override; empty uses the provider default."
    )
    default_timeout_s: float = Field(
        default=60.0, gt=0.0, description="Per-call deadline; completions are slow."
    )
    default_max_tokens: int = Field(
        default=1024, ge=1, description="Completion ceiling; Anthropic requires one."
    )
    anthropic_version: str = Field(
        default="2023-06-01", description="Pinned Anthropic API version header."
    )
