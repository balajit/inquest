"""Settings. Dotted names documented, env vars match dots with underscores.

Canonical dotted form (docs, logs) maps to env by uppercasing and replacing
`.` with `_`: `inquest.llm.routing.model` reads `INQUEST_LLM_ROUTING_MODEL`.
This mirrors the estate convention (`restclient.def.<client>.endpoint` and
friends): flat, explicit, one variable per leaf, no invented names.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings

LlmProvider = Literal["openai", "anthropic", "google", "muse", "azure"]
"""Closed provider vocabulary. New providers add a driver plus a block below."""


class LlmConfig(InquestBaseSettings):
    """LLM client settings. Secrets stay in SecretStr, never in logs."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_", frozen=True, extra="forbid")

    llm_default_provider: LlmProvider = Field(
        default="openai", description="Canonical: inquest.llm.default-provider."
    )
    llm_default_model: str = Field(
        default="", description="Canonical: inquest.llm.default-model. Empty fails closed."
    )
    llm_default_timeout_s: float = Field(
        default=60.0, gt=0.0, description="Canonical: inquest.llm.default-timeout-s."
    )
    llm_default_max_tokens: int = Field(
        default=1024, ge=1, description="Canonical: inquest.llm.default-max-tokens."
    )
    llm_default_api_key: SecretStr = Field(
        default=SecretStr(""),
        description="Canonical: inquest.llm.default-api-key. Azure connection key.",
    )
    llm_default_end_point: str = Field(
        default="",
        description="Canonical: inquest.llm.default-end-point. Azure resource URL.",
    )
    llm_default_deployment: str = Field(
        default="",
        description="Canonical: inquest.llm.default-deployment. Azure deployment name.",
    )
    llm_default_api_version: str = Field(
        default="2024-02-01",
        description="Canonical: inquest.llm.default-api-version. Azure api-version query.",
    )
    llm_routing_provider: LlmProvider | None = Field(
        default=None, description="Canonical: inquest.llm.routing.provider. Falls back to default."
    )
    llm_routing_model: str = Field(
        default="", description="Canonical: inquest.llm.routing.model. Falls back to default."
    )
    llm_routing_temperature: float = Field(
        default=0.0, ge=0.0, le=2.0, description="Canonical: inquest.llm.routing.temperature."
    )
    llm_routing_max_tokens: int | None = Field(
        default=None,
        ge=1,
        description="Canonical: inquest.llm.routing.max-tokens. Falls back to default.",
    )
    llm_openai_messaging_endpoint: str = Field(
        default="", description="Canonical: inquest.llm.openai.messaging.endpoint."
    )
    llm_openai_messaging_api_key: SecretStr = Field(
        default=SecretStr(""), description="Canonical: inquest.llm.openai.messaging.api-key."
    )
    llm_openai_messaging_api_version: str = Field(
        default="",
        description="Canonical: inquest.llm.openai.messaging.api-version (unused).",
    )
    llm_openai_messaging_timeout_s: float | None = Field(
        default=None, gt=0.0, description="Canonical: inquest.llm.openai.messaging.timeout-s."
    )
    llm_anthropic_messaging_endpoint: str = Field(
        default="", description="Canonical: inquest.llm.anthropic.messaging.endpoint."
    )
    llm_anthropic_messaging_api_key: SecretStr = Field(
        default=SecretStr(""),
        description="Canonical: inquest.llm.anthropic.messaging.api-key.",
    )
    llm_anthropic_messaging_api_version: str = Field(
        default="",
        description="Canonical: inquest.llm.anthropic.messaging.api-version (header).",
    )
    llm_anthropic_messaging_timeout_s: float | None = Field(
        default=None, gt=0.0, description="Canonical: inquest.llm.anthropic.messaging.timeout-s."
    )
    llm_google_messaging_endpoint: str = Field(
        default="", description="Canonical: inquest.llm.google.messaging.endpoint."
    )
    llm_google_messaging_api_key: SecretStr = Field(
        default=SecretStr(""),
        description="Canonical: inquest.llm.google.messaging.api-key.",
    )
    llm_google_messaging_api_version: str = Field(
        default="",
        description="Canonical: inquest.llm.google.messaging.api-version (path).",
    )
    llm_google_messaging_timeout_s: float | None = Field(
        default=None, gt=0.0, description="Canonical: inquest.llm.google.messaging.timeout-s."
    )
    llm_muse_messaging_endpoint: str = Field(
        default="", description="Canonical: inquest.llm.muse.messaging.endpoint."
    )
    llm_muse_messaging_api_key: SecretStr = Field(
        default=SecretStr(""), description="Canonical: inquest.llm.muse.messaging.api-key."
    )
    llm_muse_messaging_timeout_s: float | None = Field(
        default=None, gt=0.0, description="Canonical: inquest.llm.muse.messaging.timeout-s."
    )


class ResolvedLlm(BaseModel):
    """One bound instance. Built by the factory; drivers never read raw config."""

    model_config = ConfigDict(frozen=True)

    provider: str = Field(description="Driver name that answered.")
    model: str = Field(description="Model id to call.")
    endpoint: str = Field(description="Base URL; empty means the driver default.")
    deployment: str = Field(
        default="", description="Azure deployment name; empty for other providers."
    )
    api_key: SecretStr = Field(description="Provider key for this instance.")
    api_version: str = Field(default="", description="Version token; empty means driver default.")
    timeout_s: float = Field(gt=0.0, description="Per-call deadline for this instance.")
    temperature: float = Field(
        ge=0.0, le=2.0, description="Sampling temperature for this instance."
    )
    max_tokens: int = Field(ge=1, description="Completion ceiling for this instance.")


__all__ = ["LlmConfig", "LlmProvider", "ResolvedLlm"]
