"""Client construction. Config names the provider; callers only see the port."""

from __future__ import annotations

import httpx

from inquest.foundation.llm.config import LlmConfig
from inquest.foundation.llm.core.anthropic import AnthropicCompletionClient
from inquest.foundation.llm.core.google import GoogleCompletionClient
from inquest.foundation.llm.core.muse import MuseCompletionClient
from inquest.foundation.llm.core.openai import OpenAICompletionClient
from inquest.foundation.llm.interface import LlmCompletionPort
from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency import NotConfiguredError

logger = get_logger(__name__)


def build_llm_client(
    config: LlmConfig, client: httpx.AsyncClient | None = None
) -> LlmCompletionPort:
    """Build the configured driver. Empty key fails closed before any I/O."""
    if not config.api_key.get_secret_value():
        raise NotConfiguredError("llm api key is not configured")
    if config.provider == "openai":
        driver: LlmCompletionPort = OpenAICompletionClient(config, client)
    elif config.provider == "anthropic":
        driver = AnthropicCompletionClient(config, client)
    elif config.provider == "google":
        driver = GoogleCompletionClient(config, client)
    else:
        driver = MuseCompletionClient(config, client)
    logger.info("llm client built provider=%s model=%s", config.provider, config.model)
    return driver


__all__ = ["build_llm_client"]
