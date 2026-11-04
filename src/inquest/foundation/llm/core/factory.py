"""Client construction. Purposes select; providers connect; callers only see the port."""

from __future__ import annotations

import httpx

from inquest.foundation.llm.config import LlmConfig, ResolvedLlm
from inquest.foundation.llm.core.anthropic import AnthropicCompletionClient
from inquest.foundation.llm.core.azure import AzureCompletionClient
from inquest.foundation.llm.core.google import GoogleCompletionClient
from inquest.foundation.llm.core.muse import MuseCompletionClient
from inquest.foundation.llm.core.openai import OpenAICompletionClient
from inquest.foundation.llm.interface import LlmCompletionPort
from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency import NotConfiguredError

logger = get_logger(__name__)

_KNOWN_PURPOSES = ("routing",)
"""Purposes with an explicit config block. Adding one is a deliberate product decision."""


def _resolve(config: LlmConfig, purpose: str | None) -> ResolvedLlm:
    """Bind provider, model, connection, and sampling into one instance."""
    if purpose is None:
        provider = config.llm_default_provider
        model = config.llm_default_model
        temperature = 0.5
        max_tokens = config.llm_default_max_tokens
        label = "default"
    else:
        if purpose not in _KNOWN_PURPOSES:
            raise NotConfiguredError(f"unknown llm purpose: {purpose}")
        provider = config.llm_routing_provider or config.llm_default_provider
        model = config.llm_routing_model or config.llm_default_model
        temperature = config.llm_routing_temperature
        max_tokens = config.llm_routing_max_tokens or config.llm_default_max_tokens
        label = purpose
    if not model:
        raise NotConfiguredError(f"llm model is not configured for '{label}'")
    if provider == "azure":
        return _resolve_azure(config, provider, model, temperature, max_tokens, label)
    endpoint = getattr(config, f"llm_{provider}_messaging_endpoint", "")
    api_key = getattr(config, f"llm_{provider}_messaging_api_key", None)
    api_version = getattr(config, f"llm_{provider}_messaging_api_version", "")
    timeout = getattr(config, f"llm_{provider}_messaging_timeout_s", None)
    if api_key is None or not api_key.get_secret_value():
        raise NotConfiguredError(f"llm api key is not configured for '{label}'")
    return ResolvedLlm(
        provider=provider,
        model=model,
        endpoint=endpoint,
        api_key=api_key,
        api_version=api_version or "",
        timeout_s=timeout or config.llm_default_timeout_s,
        temperature=temperature,
        max_tokens=max_tokens,
    )


def _resolve_azure(
    config: LlmConfig,
    provider: str,
    model: str,
    temperature: float,
    max_tokens: int,
    label: str,
) -> ResolvedLlm:
    """Bind the Azure connection. Endpoint, key, and deployment live at the
    default level (one Azure resource per topology); sampling still varies
    per purpose. Each missing piece fails closed by name."""
    api_key = config.llm_default_api_key
    if not api_key.get_secret_value():
        raise NotConfiguredError(f"llm api key is not configured for '{label}'")
    endpoint = config.llm_default_end_point.rstrip("/")
    if not endpoint:
        raise NotConfiguredError(f"llm azure endpoint is not configured for '{label}'")
    deployment = config.llm_default_deployment
    if not deployment:
        raise NotConfiguredError(f"llm azure deployment is not configured for '{label}'")
    return ResolvedLlm(
        provider=provider,
        model=model,
        endpoint=endpoint,
        deployment=deployment,
        api_key=api_key,
        api_version=config.llm_default_api_version,
        timeout_s=config.llm_default_timeout_s,
        temperature=temperature,
        max_tokens=max_tokens,
    )


def build_llm_client(
    config: LlmConfig, client: httpx.AsyncClient | None = None
) -> LlmCompletionPort:
    """Build the default instance from top-level defaults. Empty model fails closed."""
    resolved = _resolve(config, None)
    built = _build(resolved, client)
    logger.info(
        "llm client built purpose=default provider=%s model=%s",
        resolved.provider,
        resolved.model,
    )
    return built


def build_llm_client_for(
    config: LlmConfig, purpose: str, client: httpx.AsyncClient | None = None
) -> LlmCompletionPort:
    """Build the instance for one purpose. Unknown purposes fail closed by name."""
    resolved = _resolve(config, purpose)
    built = _build(resolved, client)
    logger.info(
        "llm client built purpose=%s provider=%s model=%s",
        purpose,
        resolved.provider,
        resolved.model,
    )
    return built


def _build(resolved: ResolvedLlm, client: httpx.AsyncClient | None) -> LlmCompletionPort:
    """Construct the driver for a resolved instance."""
    if resolved.provider == "openai":
        return OpenAICompletionClient(resolved, client)
    if resolved.provider == "anthropic":
        return AnthropicCompletionClient(resolved, client)
    if resolved.provider == "google":
        return GoogleCompletionClient(resolved, client)
    if resolved.provider == "azure":
        return AzureCompletionClient(resolved, client)
    return MuseCompletionClient(resolved, client)


__all__ = ["build_llm_client", "build_llm_client_for"]
